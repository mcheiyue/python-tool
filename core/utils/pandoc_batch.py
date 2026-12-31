"""共享的 Pandoc 有界并行批处理执行器（纯 Python、零 Qt）。

核心职责：
1. 使用 ``concurrent.futures.ThreadPoolExecutor`` 在有界并发数下并行执行 Pandoc 子进程，
   默认并发数上限为 ``min(4, os.cpu_count() or 1)``，支持可选 ``max_workers`` 覆盖。
2. 当任务数 ``<= 1`` 或 ``max_workers == 1`` 时直接回退为串行执行，避免线程池开销。
3. 使用 ``threading.Event`` 跟踪取消状态，并在 ``threading.Lock`` 保护下维护活动中的
   ``subprocess.Popen`` 句柄，确保调用 ``cancel()``/``stop()`` 时取消未启动任务并干净终止
   运行中的 Pandoc 子进程。
4. 在协调线程（coordinator thread）上以线程安全顺序触发 ``on_log``、``on_progress`` 与
   ``on_finished`` 回调，保持初始 ``(0, total, ...)`` 与结束 ``(total, total, "完成")``
   进度回调语义及准确的 ``(success, fail)`` 统计。
5. 提供多文件 DOCX 转 Markdown 的隔离媒体目录分配器，避免并发写入 ``media/`` 冲突。
"""

from __future__ import annotations

import os
import platform
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple, TypeVar

from core.utils.subprocess_paths import normalize_subprocess_path

DEFAULT_MAX_WORKERS = 4
_ORIG_SUBPROCESS_RUN = subprocess.run

T = TypeVar("T")


class PandocCancelledError(Exception):
    """表示当前 Pandoc 转换项因批量任务取消而中止。"""


@dataclass(frozen=True)
class PandocExecResult:
    """单次 Pandoc 子进程执行的结构化结果。"""

    returncode: Optional[int]
    stderr: str
    timed_out: bool = False
    cancelled: bool = False
    error: Optional[str] = None


@dataclass
class _ItemOutcome:
    """工作线程返回给协调线程的单文件执行结果。"""

    item: object
    ok: bool = False
    cancelled: bool = False
    error: Optional[str] = None
    logs: List[str] = field(default_factory=list)


def resolve_max_workers(max_workers: Optional[int] = None) -> int:
    """解析批处理并发工作线程数，默认 ``min(4, os.cpu_count() or 1)``。"""
    if max_workers is None:
        return min(DEFAULT_MAX_WORKERS, os.cpu_count() or 1)
    workers = int(max_workers)
    if workers < 1:
        raise ValueError("max_workers must be >= 1")
    return workers


def _windows_subprocess_kwargs() -> dict:
    """在 Windows 下返回隐藏控制台窗口的 subprocess 关键字参数。"""
    startupinfo = None
    creationflags = 0

    if platform.system() == "Windows":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    return {
        "startupinfo": startupinfo,
        "creationflags": creationflags,
    }


def _decode_stderr(stderr: object) -> str:
    if isinstance(stderr, bytes):
        return stderr.decode("utf-8", errors="ignore")
    if isinstance(stderr, str):
        return stderr
    return ""


def _terminate_process(proc: subprocess.Popen, grace_seconds: float = 0.5) -> None:
    """尝试优雅终止单个子进程，超时后强制结束。"""
    try:
        if proc.poll() is not None:
            return
        proc.terminate()
    except OSError:
        return

    try:
        proc.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=2.0)
        except (OSError, subprocess.TimeoutExpired):
            pass
    except OSError:
        pass


class PandocCancelToken:
    """线程安全的取消令牌与活动子进程注册表。"""

    def __init__(self, *, grace_seconds: float = 0.5, kill_wait_seconds: float = 2.0) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._active_procs: Set[subprocess.Popen] = set()
        self._terminating_procs: Set[subprocess.Popen] = set()
        self._grace_seconds = grace_seconds
        self._kill_wait_seconds = kill_wait_seconds

    def is_cancelled(self) -> bool:
        """返回是否已收到取消请求。"""
        return self._event.is_set()

    def register(self, proc: subprocess.Popen) -> bool:
        """注册活动中的子进程；若已取消则返回 ``False`` 以便调用方立即终止。"""
        with self._lock:
            if self._event.is_set():
                return False
            self._active_procs.add(proc)
            return True

    def unregister(self, proc: subprocess.Popen) -> None:
        """注销已结束的子进程句柄。"""
        with self._lock:
            self._active_procs.discard(proc)
            self._terminating_procs.discard(proc)

    def _terminate_procs_worker(self, procs: List[subprocess.Popen]) -> None:
        """在后台守护线程中异步终止活动子进程，宽限期超时后强制 kill。"""
        try:
            # 第一阶段：立即向全部活动子进程发出终止信号
            alive: List[subprocess.Popen] = []
            for proc in procs:
                try:
                    if proc.poll() is None:
                        proc.terminate()
                        alive.append(proc)
                except OSError:
                    continue

            if not alive:
                return

            # 第二阶段：在共享宽限期截止时间内等待优雅退出
            grace_deadline = time.monotonic() + self._grace_seconds
            still_alive: List[subprocess.Popen] = []
            for proc in alive:
                try:
                    if proc.poll() is not None:
                        continue
                    remaining = max(0.0, grace_deadline - time.monotonic())
                    proc.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    still_alive.append(proc)
                except OSError:
                    continue

            if not still_alive:
                return

            # 第三阶段：对宽限期后仍存活的子进程批量强制 kill，并在共享截止时间内回收
            killed: List[subprocess.Popen] = []
            for proc in still_alive:
                try:
                    if proc.poll() is None:
                        proc.kill()
                        killed.append(proc)
                except OSError:
                    continue

            kill_deadline = time.monotonic() + self._kill_wait_seconds
            for proc in killed:
                try:
                    if proc.poll() is not None:
                        continue
                    remaining = max(0.0, kill_deadline - time.monotonic())
                    proc.wait(timeout=remaining)
                except (OSError, subprocess.TimeoutExpired):
                    continue
        finally:
            with self._lock:
                for proc in procs:
                    self._terminating_procs.discard(proc)

    def cancel(self) -> None:
        """标记取消并在后台守护线程中异步终止活动子进程（不阻塞调用线程）。"""
        with self._lock:
            self._event.set()
            procs = [
                proc
                for proc in self._active_procs
                if proc not in self._terminating_procs
            ]
            self._terminating_procs.update(procs)

        if not procs:
            return

        cleaner = threading.Thread(
            target=self._terminate_procs_worker,
            args=(procs,),
            name="pandoc-cancel-cleaner",
            daemon=True,
        )
        cleaner.start()


def run_pandoc_process(
    cmd: Sequence[str],
    *,
    timeout: Optional[float] = None,
    cancel_token: Optional[PandocCancelToken] = None,
    hide_window: bool = True,
    legacy_check_mode: bool = False,
) -> PandocExecResult:
    """执行一次 Pandoc 子进程，支持取消跟踪、超时控制与 Windows 窗口隐藏。

    始终以 ``shell=False`` 执行命令列表。当测试替身 monkeypatch 了 ``subprocess.run`` 时，
    自动兼容并委派至被替换的 ``subprocess.run``，避免破坏既有参数注入与 XSS 单元测试。
    """
    if cancel_token is not None and cancel_token.is_cancelled():
        return PandocExecResult(returncode=None, stderr="", cancelled=True)

    cmd_list = list(cmd)

    # 兼容既有测试中直接 monkeypatch subprocess.run 的场景
    if subprocess.run is not _ORIG_SUBPROCESS_RUN:
        try:
            if legacy_check_mode:
                result = subprocess.run(cmd_list, check=True, capture_output=True)
                return PandocExecResult(
                    returncode=getattr(result, "returncode", 0),
                    stderr=_decode_stderr(getattr(result, "stderr", b"")),
                )
            run_kwargs: dict = {"capture_output": True}
            if timeout is not None:
                run_kwargs["timeout"] = timeout
            if hide_window and platform.system() == "Windows":
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                run_kwargs["startupinfo"] = startupinfo
            result = subprocess.run(cmd_list, **run_kwargs)
            return PandocExecResult(
                returncode=getattr(result, "returncode", 0),
                stderr=_decode_stderr(getattr(result, "stderr", b"")),
            )
        except subprocess.CalledProcessError as exc:
            return PandocExecResult(
                returncode=exc.returncode,
                stderr=_decode_stderr(exc.stderr),
            )
        except subprocess.TimeoutExpired:
            return PandocExecResult(
                returncode=None,
                stderr="",
                timed_out=True,
                error=f"转换超时 (>{timeout}秒)" if timeout is not None else "转换超时",
            )
        except Exception as exc:
            return PandocExecResult(
                returncode=None,
                stderr="",
                error=str(exc),
            )

    win_kwargs = _windows_subprocess_kwargs() if hide_window else {}

    try:
        proc = subprocess.Popen(
            cmd_list,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            **win_kwargs,
        )
    except Exception as exc:
        if cancel_token is not None and cancel_token.is_cancelled():
            return PandocExecResult(returncode=None, stderr="", cancelled=True)
        return PandocExecResult(returncode=None, stderr="", error=str(exc))

    if cancel_token is not None and not cancel_token.register(proc):
        _terminate_process(proc)
        return PandocExecResult(returncode=None, stderr="", cancelled=True)

    try:
        _, stderr_bytes = proc.communicate(timeout=timeout)
        stderr_text = _decode_stderr(stderr_bytes)
        if cancel_token is not None and cancel_token.is_cancelled() and proc.returncode != 0:
            return PandocExecResult(
                returncode=proc.returncode,
                stderr=stderr_text,
                cancelled=True,
            )
        return PandocExecResult(
            returncode=proc.returncode,
            stderr=stderr_text,
        )
    except subprocess.TimeoutExpired:
        _terminate_process(proc)
        try:
            proc.communicate(timeout=1.0)
        except Exception:
            pass
        if cancel_token is not None and cancel_token.is_cancelled():
            return PandocExecResult(returncode=None, stderr="", cancelled=True)
        return PandocExecResult(
            returncode=None,
            stderr="",
            timed_out=True,
            error=f"转换超时 (>{timeout}秒)" if timeout is not None else "转换超时",
        )
    except Exception as exc:
        if cancel_token is not None and cancel_token.is_cancelled():
            return PandocExecResult(returncode=None, stderr="", cancelled=True)
        return PandocExecResult(returncode=None, stderr="", error=str(exc))
    finally:
        if cancel_token is not None:
            cancel_token.unregister(proc)


def allocate_output_paths(
    files: Sequence[str],
    output_dir: Optional[str],
    output_ext: str,
) -> List[str]:
    """为批量转换预分配互不冲突的输出文件路径。

    同一输出目录下保持首个（或唯一）文件的默认文件名 ``<stem><output_ext>`` 不变；
    仅当同一输出目录下出现重名（Windows 下通过 ``os.path.normcase`` 不区分大小写判重）时，
    依次追加后缀 ``<stem>_2<output_ext>``、``<stem>_3<output_ext>`` 等。
    """
    used_by_dir: Dict[str, Set[str]] = {}
    allocated: List[str] = []

    for file_path in files:
        file_name = os.path.basename(file_path)
        stem = os.path.splitext(file_name)[0]
        target_dir = output_dir if output_dir else os.path.dirname(file_path)
        dir_key = os.path.normcase(os.path.normpath(target_dir)) if target_dir else ""
        used = used_by_dir.setdefault(dir_key, set())

        candidate_stem = stem
        suffix = 2
        while os.path.normcase(candidate_stem + output_ext) in used:
            candidate_stem = f"{stem}_{suffix}"
            suffix += 1
        candidate_name = candidate_stem + output_ext
        used.add(os.path.normcase(candidate_name))

        out_path = os.path.join(target_dir, candidate_name) if target_dir else candidate_name
        allocated.append(out_path)

    return allocated


def allocate_isolated_media_dirs(output_paths: Sequence[str]) -> List[str]:
    """为多文件 DOCX→Markdown 批次分配互不冲突的媒体输出目录。

    每个输出文件分配 ``<output_dir>/media/<output_stem>``；若同一输出目录下存在
    同名 stem（不区分大小写），依次消歧为 ``<output_stem>_2``、``<output_stem>_3`` 等。
    """
    used_by_dir: Dict[str, Set[str]] = {}
    allocated: List[str] = []

    for out_path in output_paths:
        safe_out = normalize_subprocess_path(out_path)
        out_dir = os.path.dirname(safe_out)
        dir_key = os.path.normcase(os.path.normpath(out_dir))
        used = used_by_dir.setdefault(dir_key, set())

        stem = os.path.splitext(os.path.basename(safe_out))[0] or "doc"
        candidate = stem
        suffix = 2
        while candidate.lower() in used:
            candidate = f"{stem}_{suffix}"
            suffix += 1
        used.add(candidate.lower())

        allocated.append(
            normalize_subprocess_path(os.path.join(out_dir, "media", candidate))
        )

    return allocated


def run_pandoc_batch(
    items: Iterable[T],
    worker: Callable[[T, Callable[[str], None], PandocCancelToken], None],
    *,
    max_workers: Optional[int] = None,
    cancel_token: Optional[PandocCancelToken] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    on_log: Optional[Callable[[str], None]] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    on_finished: Optional[Callable[[int, int], None]] = None,
    initial_progress_text: Optional[str] = None,
    item_label: Optional[Callable[[T], str]] = None,
    stop_message: str = "任务停止",
) -> Tuple[int, int]:
    """执行有界并行（或串行回退）的 Pandoc 批处理任务。

    所有 ``on_log``、``on_progress``、``on_finished`` 回调均严格在调用本函数的
    协调线程上按序触发。
    """
    item_list = list(items)
    total = len(item_list)
    workers = resolve_max_workers(max_workers)
    token = cancel_token if cancel_token is not None else PandocCancelToken()

    def emit_log(msg: str) -> None:
        if on_log:
            on_log(msg)

    def label_for(item: T) -> str:
        if item_label is not None:
            return item_label(item)
        return os.path.basename(str(item))

    def is_stopped() -> bool:
        if token.is_cancelled():
            return True
        if should_stop is not None and should_stop():
            token.cancel()
            return True
        return False

    if total == 0:
        if on_finished:
            on_finished(0, 0)
        return 0, 0

    if on_progress:
        first_msg = (
            initial_progress_text
            if initial_progress_text is not None
            else f"正在处理: {label_for(item_list[0])}"
        )
        on_progress(0, total, first_msg)

    if is_stopped():
        emit_log(stop_message)
        if on_finished:
            on_finished(0, 0)
        return 0, 0

    success = 0
    fail = 0
    completed = 0

    def execute_item(item: T) -> _ItemOutcome:
        buffered_logs: List[str] = []
        if is_stopped():
            return _ItemOutcome(item=item, cancelled=True, logs=buffered_logs)
        try:
            worker(item, buffered_logs.append, token)
            if token.is_cancelled():
                return _ItemOutcome(item=item, cancelled=True, logs=buffered_logs)
            return _ItemOutcome(item=item, ok=True, logs=buffered_logs)
        except PandocCancelledError:
            return _ItemOutcome(item=item, cancelled=True, logs=buffered_logs)
        except Exception as exc:
            if token.is_cancelled():
                return _ItemOutcome(item=item, cancelled=True, logs=buffered_logs)
            return _ItemOutcome(item=item, ok=False, error=str(exc), logs=buffered_logs)

    def handle_outcome(outcome: _ItemOutcome) -> None:
        nonlocal success, fail, completed
        for msg in outcome.logs:
            emit_log(msg)
        if outcome.ok:
            success += 1
        else:
            fail += 1
            if outcome.error and outcome.error not in outcome.logs:
                emit_log(f"失败 {label_for(outcome.item)}: {outcome.error}")
        completed += 1
        if on_progress and completed < total:
            on_progress(completed, total, f"已完成: {label_for(outcome.item)}")

    cancelled = False

    if total <= 1 or workers == 1:
        for item in item_list:
            if is_stopped():
                cancelled = True
                break
            outcome = execute_item(item)
            if outcome.cancelled:
                cancelled = True
                break
            handle_outcome(outcome)
            if is_stopped():
                cancelled = True
                break
    else:
        executor = ThreadPoolExecutor(max_workers=min(workers, total))
        futures = [executor.submit(execute_item, item) for item in item_list]
        try:
            for future in as_completed(futures):
                if future.cancelled():
                    cancelled = True
                    continue
                outcome = future.result()
                if outcome.cancelled:
                    cancelled = True
                    for pending in futures:
                        pending.cancel()
                    continue
                handle_outcome(outcome)
                if is_stopped():
                    cancelled = True
                    for pending in futures:
                        pending.cancel()
        finally:
            executor.shutdown(wait=True, cancel_futures=True)

    if cancelled or is_stopped():
        emit_log(stop_message)
    elif on_progress:
        on_progress(total, total, "完成")

    if on_finished:
        on_finished(success, fail)

    return success, fail


def is_pandoc_tool_available(tool: object, *, check_disabled: bool = True) -> bool:
    """检查 Pandoc 工具是否已安装且未被禁用（兼容省略 ``is_disabled`` 的精简测试桩）。"""
    if tool is None or not tool.check_installed():
        return False
    return not (check_disabled and getattr(tool, "is_disabled", False))


def exec_pandoc_command(
    pandoc_tool: object,
    args: Sequence[str],
    *,
    on_log: Optional[Callable[[str], None]] = None,
    pandoc_path: Optional[str] = None,
    cancel_token: Optional[PandocCancelToken] = None,
    timeout: Optional[float] = None,
    hide_window: bool = True,
    legacy_check_mode: bool = False,
    timeout_message: Optional[str] = None,
    execution_error_prefix: str = "Pandoc Execution Error: ",
    process_error_prefix: str = "Pandoc Error: ",
    error_logger: Optional[Callable[[str], None]] = None,
) -> bool:
    """解析 Pandoc 路径并执行单次命令，统一处理取消、超时、异常与非零返回码。"""
    resolved_path = pandoc_path if pandoc_path is not None else (
        pandoc_tool.get_path() if pandoc_tool is not None else None
    )
    if not resolved_path:
        return False

    result = run_pandoc_process(
        [resolved_path, *args],
        timeout=timeout,
        cancel_token=cancel_token,
        hide_window=hide_window,
        legacy_check_mode=legacy_check_mode,
    )
    if result.cancelled:
        if cancel_token is not None:
            raise PandocCancelledError()
        return False
    if result.timed_out:
        if on_log:
            on_log(timeout_message if timeout_message is not None else f"{execution_error_prefix}{result.error or 'timeout'}")
        if error_logger is not None:
            error_logger("Pandoc conversion timeout")
        return False
    if result.error is not None:
        if on_log:
            on_log(f"{execution_error_prefix}{result.error}")
        if error_logger is not None:
            error_logger(f"Pandoc execution error: {result.error}")
        return False
    if result.returncode != 0:
        if on_log:
            on_log(f"{process_error_prefix}{result.stderr}")
        if error_logger is not None:
            error_logger(f"Pandoc error: {result.stderr}")
        return False
    return True


def run_converter_pandoc_batch(
    files: Sequence[str],
    output_dir: Optional[str],
    output_ext: str,
    convert_item: Callable[[str, str, Callable[[str], None], str, Optional[str], PandocCancelToken], bool],
    *,
    pandoc_path: str,
    cancel_token: Optional[PandocCancelToken] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    on_log: Optional[Callable[[str], None]] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    on_finished: Optional[Callable[[int, int], None]] = None,
    max_workers: Optional[int] = None,
    isolate_media: bool = False,
    success_arrow: str = "->",
    on_item_success: Optional[Callable[[str, str], None]] = None,
    on_item_error: Optional[Callable[[str, Exception], None]] = None,
    batch_runner: Optional[Callable[..., Tuple[int, int]]] = None,
) -> Tuple[int, int]:
    """为 Pandoc 转换器编排输出路径分配、媒体目录隔离与单文件错误/取消包装。"""
    out_paths = allocate_output_paths(files, output_dir, output_ext)
    media_dirs: List[Optional[str]] = (
        list(allocate_isolated_media_dirs(out_paths))
        if isolate_media and len(files) > 1
        else [None] * len(files)
    )
    tasks = list(zip(files, out_paths, media_dirs))

    def worker(task: Tuple[str, str, Optional[str]], item_log_cb: Callable[[str], None], token: PandocCancelToken) -> None:
        file_path, out_path, media_dir = task
        file_name = os.path.basename(file_path)
        last_msg: Optional[str] = None

        def item_log(msg: str) -> None:
            nonlocal last_msg
            last_msg = msg
            item_log_cb(msg)

        try:
            ok = convert_item(file_path, out_path, item_log, pandoc_path, media_dir, token)
        except PandocCancelledError:
            raise
        except Exception as exc:
            if on_item_error is not None:
                on_item_error(file_name, exc)
            raise

        if token.is_cancelled():
            raise PandocCancelledError()
        if not ok:
            raise RuntimeError(last_msg or f"转换失败: {file_name}")

        item_log_cb(f"✅ 成功: {file_name} {success_arrow} {os.path.basename(out_path)}")
        if on_item_success is not None:
            on_item_success(file_name, out_path)

    runner = batch_runner if batch_runner is not None else run_pandoc_batch
    return runner(
        tasks,
        worker,
        max_workers=max_workers,
        cancel_token=cancel_token,
        should_stop=should_stop,
        on_log=on_log,
        on_progress=on_progress,
        on_finished=on_finished,
        item_label=lambda task: os.path.basename(task[0]),
    )

