"""共享的 LibreOffice 无头批处理执行器（纯 Python、零 Qt）。

核心职责：
1. 前置格式校验（可选），不支持的文件立即计入失败，不传入 LibreOffice。
2. 按解析后的目标输出目录与目标格式分组，并保持原始输入顺序。
3. 在组内按最大文件数、操作系统命令行长度上限（低于 Windows 32,767 字符限制）
   与输出文件名主干（stem）互斥规则拆分为有界分块（chunk）。
4. 每个分块使用独立的临时 ``-env:UserInstallation`` 用户配置目录（``finally`` 中清理）、
   按分块大小缩放的超时时间，以及 Windows 窗口隐藏配置，以单次 ``soffice`` 调用执行。
5. 分块完成后校验预期输出文件；当分块失败、超时或缺失预期输出时，仅对未完成文件
   逐个回退为单文件转换，保证单文件错误隔离，并在分块间与回退前检查取消状态。
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from core.utils.subprocess_paths import (
    normalize_optional_subprocess_path,
    normalize_subprocess_path,
)

DEFAULT_MAX_FILES_PER_CHUNK = 50
# Windows CreateProcess 命令行上限为 32,767 字符；保留充足余量用于引号与临时配置路径。
DEFAULT_MAX_CMD_LENGTH = 24000
DEFAULT_BASE_TIMEOUT = 120
DEFAULT_PER_FILE_TIMEOUT = 30
DEFAULT_MAX_TIMEOUT = 900
_PROFILE_URI_BUDGET_PADDING = 256


@dataclass(frozen=True)
class LibreOfficeBatchItem:
    """经过规范化的单个 LibreOffice 转换项。"""

    input_path: str
    abs_input: str
    file_name: str
    target_dir: str
    output_format: str
    expected_output: str
    stem_key: str


@dataclass(frozen=True)
class _SofficeExecResult:
    """单次 soffice 子进程调用的结构化结果。"""

    returncode: Optional[int]
    stderr: str
    timed_out: bool = False
    error: Optional[str] = None


def calculate_chunk_timeout(
    file_count: int,
    *,
    base_timeout: int = DEFAULT_BASE_TIMEOUT,
    per_file_timeout: int = DEFAULT_PER_FILE_TIMEOUT,
    max_timeout: int = DEFAULT_MAX_TIMEOUT,
) -> int:
    """按分块文件数计算子进程超时时间（秒）。单文件保持 base_timeout。"""
    count = max(1, int(file_count))
    scaled = base_timeout + per_file_timeout * (count - 1)
    return min(max_timeout, max(base_timeout, scaled))


def build_soffice_command(
    soffice_path: str,
    profile_dir: str,
    output_format: str,
    target_dir: str,
    input_paths: Sequence[str],
) -> List[str]:
    """构建无头 LibreOffice CLI 命令，确保输入路径位于命令末尾以兼容单文件断言。"""
    profile_uri = Path(profile_dir).resolve().as_uri()
    return [
        soffice_path,
        f"-env:UserInstallation={profile_uri}",
        "--headless",
        "--convert-to",
        output_format,
        "--outdir",
        target_dir,
        *input_paths,
    ]


def _windows_subprocess_kwargs() -> dict:
    """在 Windows 下返回隐藏控制台窗口的 subprocess.run 关键字参数。"""
    startupinfo = None
    creationflags = 0

    if platform.system() == "Windows":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        creationflags = subprocess.CREATE_NO_WINDOW

    return {
        "startupinfo": startupinfo,
        "creationflags": creationflags,
    }


def _file_stat_signature(path: str) -> Optional[Tuple[int, int]]:
    """返回文件状态签名 (mtime_ns, size)；不存在时返回 None。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _estimate_base_command_length(
    soffice_path: str,
    output_format: str,
    target_dir: str,
) -> int:
    """估算不含输入文件列表的基础命令行长度（为临时配置 URI 预留余量）。"""
    placeholder_profile = "-env:UserInstallation=file:///" + ("x" * _PROFILE_URI_BUDGET_PADDING)
    base_cmd = [
        soffice_path,
        placeholder_profile,
        "--headless",
        "--convert-to",
        output_format,
        "--outdir",
        target_dir,
    ]
    return len(subprocess.list2cmdline(base_cmd))


def _estimate_arg_length(arg: str) -> int:
    """估算追加单个位置参数后的命令行增量长度（含分隔空格）。"""
    return len(subprocess.list2cmdline([arg])) + 1


def plan_libreoffice_chunks(
    items: Sequence[LibreOfficeBatchItem],
    soffice_path: str,
    *,
    max_files_per_chunk: int = DEFAULT_MAX_FILES_PER_CHUNK,
    max_cmd_length: int = DEFAULT_MAX_CMD_LENGTH,
) -> List[List[LibreOfficeBatchItem]]:
    """按目标目录与目标格式分组，并拆分为有界且同主干互斥的分块，同时保留输入顺序。"""
    if max_files_per_chunk < 1:
        raise ValueError("max_files_per_chunk must be >= 1")

    groups: Dict[Tuple[str, str], List[LibreOfficeBatchItem]] = {}
    for item in items:
        key = (
            os.path.normcase(os.path.normpath(item.target_dir)),
            item.output_format.lower(),
        )
        groups.setdefault(key, []).append(item)

    chunks: List[List[LibreOfficeBatchItem]] = []
    for group_items in groups.values():
        first = group_items[0]
        base_len = _estimate_base_command_length(
            soffice_path, first.output_format, first.target_dir
        )

        current_chunk: List[LibreOfficeBatchItem] = []
        current_stems: set[str] = set()
        current_len = base_len

        for item in group_items:
            arg_len = _estimate_arg_length(item.abs_input)
            must_split = bool(current_chunk) and (
                len(current_chunk) >= max_files_per_chunk
                or item.stem_key in current_stems
                or (current_len + arg_len) > max_cmd_length
            )

            if must_split:
                chunks.append(current_chunk)
                current_chunk = []
                current_stems = set()
                current_len = base_len

            current_chunk.append(item)
            current_stems.add(item.stem_key)
            current_len += arg_len

        if current_chunk:
            chunks.append(current_chunk)

    return chunks


def _run_soffice_subprocess(
    soffice_path: str,
    output_format: str,
    target_dir: str,
    input_paths: Sequence[str],
    *,
    timeout: int,
) -> _SofficeExecResult:
    """使用隔离临时用户配置目录执行一次 soffice 无头转换，并在 finally 中清理配置目录。"""
    os.makedirs(target_dir, exist_ok=True)
    profile_dir = tempfile.mkdtemp(prefix="pytool_lo_profile_")
    try:
        cmd = build_soffice_command(
            soffice_path,
            profile_dir,
            output_format,
            target_dir,
            input_paths,
        )
        win_kwargs = _windows_subprocess_kwargs()
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                **win_kwargs,
            )
            return _SofficeExecResult(
                returncode=result.returncode,
                stderr=(result.stderr or "").strip(),
            )
        except subprocess.TimeoutExpired:
            return _SofficeExecResult(
                returncode=None,
                stderr="",
                timed_out=True,
                error=f"转换超时 (>{timeout}秒)",
            )
        except Exception as exc:
            return _SofficeExecResult(
                returncode=None,
                stderr="",
                error=str(exc),
            )
    finally:
        shutil.rmtree(profile_dir, ignore_errors=True)


def convert_single_file_with_libreoffice(
    input_path: str,
    output_format: str,
    output_dir: Optional[str],
    soffice_path: str,
    *,
    timeout: int = DEFAULT_BASE_TIMEOUT,
) -> dict:
    """使用隔离配置目录转换单个文件，返回 {'success', 'output_path'/'error'}。"""
    abs_input = normalize_subprocess_path(input_path)
    resolved_output_dir = normalize_optional_subprocess_path(output_dir)
    target_dir = resolved_output_dir if resolved_output_dir else os.path.dirname(abs_input)
    base_name = os.path.splitext(os.path.basename(abs_input))[0]
    expected_output = os.path.join(target_dir, f"{base_name}.{output_format}")

    exec_res = _run_soffice_subprocess(
        soffice_path,
        output_format,
        target_dir,
        [abs_input],
        timeout=timeout,
    )
    if exec_res.timed_out:
        return {"success": False, "error": exec_res.error or f"转换超时 (>{timeout}秒)"}
    if exec_res.error is not None:
        return {"success": False, "error": exec_res.error}
    if exec_res.returncode == 0:
        if os.path.exists(expected_output):
            return {"success": True, "output_path": expected_output}
        return {"success": False, "error": "输出文件未生成"}
    return {"success": False, "error": exec_res.stderr or "转换失败"}


def run_libreoffice_batch(
    file_paths: Iterable[str],
    soffice_path: str,
    output_format: str,
    output_dir: Optional[str] = None,
    *,
    format_validator: Optional[Callable[[str, str], Optional[str]]] = None,
    on_log: Optional[Callable[[str], None]] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    on_item_result: Optional[Callable[[str, bool, Optional[str], Optional[str]], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    stop_message: str = "任务停止",
    max_files_per_chunk: int = DEFAULT_MAX_FILES_PER_CHUNK,
    max_cmd_length: int = DEFAULT_MAX_CMD_LENGTH,
    base_timeout: int = DEFAULT_BASE_TIMEOUT,
    per_file_timeout: int = DEFAULT_PER_FILE_TIMEOUT,
    max_timeout: int = DEFAULT_MAX_TIMEOUT,
) -> Tuple[int, int]:
    """按目标目录与格式分块执行 LibreOffice 批量转换，支持单文件回退与取消。

    Args:
        file_paths: 输入文件路径列表。
        soffice_path: LibreOffice ``soffice`` 可执行文件路径。
        output_format: 目标格式（如 ``'pdf'``、``'docx'``）。
        output_dir: 可选统一输出目录；为 ``None`` 时输出至各源文件所在目录。
        format_validator: 可选格式校验函数 ``(input_ext, output_format) -> Optional[str]``，
            返回非空错误文案表示不支持并立即计入失败。
        on_log: 日志回调 ``(message) -> None``。
        on_progress: 进度回调 ``(completed, total, file_name) -> None``。
        on_item_result: 单文件结果回调 ``(input_path, ok, output_path, error_msg) -> None``。
        should_stop: 取消检查回调 ``() -> bool``。
        stop_message: 收到取消请求时输出的日志文案。

    Returns:
        ``(success, fail)`` 统计元组。
    """
    paths = list(file_paths)
    total = len(paths)
    if total == 0:
        return 0, 0

    def log(msg: str) -> None:
        if on_log:
            on_log(msg)

    def stopped() -> bool:
        return bool(should_stop and should_stop())

    resolved_output_dir = normalize_optional_subprocess_path(output_dir)
    success = 0
    fail = 0
    completed = 0

    def record_success(item: LibreOfficeBatchItem) -> None:
        nonlocal success, completed
        success += 1
        completed += 1
        if on_progress:
            on_progress(completed, total, item.file_name)
        log(f"✅ 成功: {item.file_name}")
        if on_item_result:
            on_item_result(item.input_path, True, item.expected_output, None)

    def record_failure(input_path: str, file_name: str, error_msg: str) -> None:
        nonlocal fail, completed
        fail += 1
        completed += 1
        if on_progress:
            on_progress(completed, total, file_name)
        log(f"❌ 失败: {file_name} ({error_msg})")
        if on_item_result:
            on_item_result(input_path, False, None, error_msg)

    # 1. 前置格式校验与规范化（保留原始顺序）
    valid_items: List[LibreOfficeBatchItem] = []
    for path in paths:
        if stopped():
            log(stop_message)
            return success, fail

        file_name = os.path.basename(path)
        if format_validator is not None:
            input_ext = os.path.splitext(path)[1][1:].lower()
            err = format_validator(input_ext, output_format)
            if err:
                record_failure(path, file_name, err)
                continue

        abs_input = normalize_subprocess_path(path)
        target_dir = resolved_output_dir if resolved_output_dir else os.path.dirname(abs_input)
        base_name = os.path.splitext(os.path.basename(abs_input))[0]
        expected_output = os.path.join(target_dir, f"{base_name}.{output_format}")

        valid_items.append(
            LibreOfficeBatchItem(
                input_path=path,
                abs_input=abs_input,
                file_name=file_name,
                target_dir=target_dir,
                output_format=output_format,
                expected_output=expected_output,
                stem_key=base_name.lower(),
            )
        )

    if not valid_items:
        return success, fail

    # 2. 分组与有界分块
    chunks = plan_libreoffice_chunks(
        valid_items,
        soffice_path,
        max_files_per_chunk=max_files_per_chunk,
        max_cmd_length=max_cmd_length,
    )

    # 3. 逐块执行并在异常/缺失输出时按单文件回退
    for chunk in chunks:
        if stopped():
            log(stop_message)
            return success, fail

        chunk_size = len(chunk)
        target_dir = chunk[0].target_dir
        timeout = calculate_chunk_timeout(
            chunk_size,
            base_timeout=base_timeout,
            per_file_timeout=per_file_timeout,
            max_timeout=max_timeout,
        )

        if chunk_size == 1:
            item = chunk[0]
            log(f"正在转换: {item.file_name}")
            exec_res = _run_soffice_subprocess(
                soffice_path,
                item.output_format,
                target_dir,
                [item.abs_input],
                timeout=timeout,
            )
            if exec_res.timed_out:
                record_failure(item.input_path, item.file_name, exec_res.error or "转换超时")
            elif exec_res.error is not None:
                record_failure(item.input_path, item.file_name, exec_res.error)
            elif exec_res.returncode == 0 and os.path.exists(item.expected_output):
                record_success(item)
            elif exec_res.returncode == 0:
                record_failure(item.input_path, item.file_name, "输出文件未生成")
            else:
                record_failure(item.input_path, item.file_name, exec_res.stderr or "转换失败")
            continue

        # 多文件分块：记录执行前输出状态，避免分块失败时误将旧文件视为成功
        log(f"正在批量转换 {chunk_size} 个文件 -> {target_dir}")
        pre_states = {
            idx: _file_stat_signature(item.expected_output)
            for idx, item in enumerate(chunk)
        }
        exec_res = _run_soffice_subprocess(
            soffice_path,
            chunk[0].output_format,
            target_dir,
            [item.abs_input for item in chunk],
            timeout=timeout,
        )

        unresolved: List[LibreOfficeBatchItem] = []
        chunk_ok = (
            not exec_res.timed_out
            and exec_res.error is None
            and exec_res.returncode == 0
        )

        for idx, item in enumerate(chunk):
            output_exists = os.path.exists(item.expected_output)
            if chunk_ok:
                if output_exists:
                    record_success(item)
                else:
                    unresolved.append(item)
            else:
                post_state = _file_stat_signature(item.expected_output)
                if output_exists and post_state != pre_states[idx]:
                    record_success(item)
                else:
                    unresolved.append(item)

        if not unresolved:
            continue

        reason = (
            exec_res.error
            if (exec_res.timed_out or exec_res.error is not None)
            else (exec_res.stderr or "部分输出文件未生成")
        )
        log(f"⚠️ 批处理分块需单文件回退 ({len(unresolved)}/{chunk_size}): {reason}")

        # 4. 仅对未完成文件逐个回退
        single_timeout = calculate_chunk_timeout(
            1,
            base_timeout=base_timeout,
            per_file_timeout=per_file_timeout,
            max_timeout=max_timeout,
        )
        for item in unresolved:
            if stopped():
                log(stop_message)
                return success, fail

            log(f"正在单文件重试: {item.file_name}")
            retry_res = _run_soffice_subprocess(
                soffice_path,
                item.output_format,
                item.target_dir,
                [item.abs_input],
                timeout=single_timeout,
            )
            if retry_res.timed_out:
                record_failure(item.input_path, item.file_name, retry_res.error or "转换超时")
            elif retry_res.error is not None:
                record_failure(item.input_path, item.file_name, retry_res.error)
            elif retry_res.returncode == 0 and os.path.exists(item.expected_output):
                record_success(item)
            elif retry_res.returncode == 0:
                record_failure(item.input_path, item.file_name, "输出文件未生成")
            else:
                record_failure(item.input_path, item.file_name, retry_res.stderr or "转换失败")

    return success, fail
