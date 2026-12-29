import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

from core.engines.pdf import ghostscript as gs_module
from core.engines.pdf.ghostscript import GhostscriptCompressor, _resolve_worker_count

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _extract_output_path(cmd) -> Path:
    out_arg = next(a for a in cmd if a.startswith("-sOutputFile="))
    return Path(out_arg.split("=", 1)[1])


def test_compress_without_gs_path_fails_early():
    compressor = GhostscriptCompressor()
    logs, events = [], []
    compressor.log.connect(logs.append)
    compressor.finished.connect(lambda ok, fail: events.append((ok, fail)))

    compressor.compress(["a.pdf", "b.pdf"], "/screen")

    assert events == [(0, 2)]
    assert any("未找到" in m for m in logs)


def test_compress_nonexistent_kwarg_path_fails_early():
    compressor = GhostscriptCompressor()
    logs, events = [], []
    compressor.log.connect(logs.append)
    compressor.finished.connect(lambda ok, fail: events.append((ok, fail)))

    compressor.compress(
        ["a.pdf"], "/screen",
        gs_path=str(PROJECT_ROOT / "no_such_gs.exe"),
    )

    assert events == [(0, 1)]
    assert any("未找到" in m for m in logs)


def test_compress_honors_existing_kwarg_path():
    compressor = GhostscriptCompressor()
    logs, events = [], []
    compressor.log.connect(logs.append)
    compressor.finished.connect(lambda ok, fail: events.append((ok, fail)))

    compressor.compress(["a.pdf"], "/screen", gs_path=sys.executable)

    assert events == [(0, 1)]
    assert not any("未找到" in m for m in logs)


def test_ghostscript_engine_has_no_app_dependency():
    for name in ("ghostscript.py", "base.py"):
        src = (PROJECT_ROOT / "core" / "engines" / "pdf" / name).read_text(encoding="utf-8")
        assert "app.container" not in src, f"{name} 仍在依赖 app.container"


def test_compress_empty_files_emits_finished_without_worker_pool(monkeypatch):
    def fail_if_pool_created(*args, **kwargs):
        raise AssertionError("空文件列表不应创建 ThreadPoolExecutor")

    monkeypatch.setattr(gs_module, "ThreadPoolExecutor", fail_if_pool_created)

    compressor = GhostscriptCompressor()
    progress_events, finished_events = [], []
    compressor.progress.connect(lambda c, t, n: progress_events.append((c, t, n)))
    compressor.finished.connect(lambda ok, fail: finished_events.append((ok, fail)))

    produced = compressor.compress([], "/screen", gs_path=sys.executable)

    assert produced == []
    assert progress_events == []
    assert finished_events == [(0, 0)]


def test_resolve_worker_count_bounds_by_cpu_count_and_override(monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    assert _resolve_worker_count(10, None) == 4
    assert _resolve_worker_count(2, None) == 2
    assert _resolve_worker_count(10, 2) == 2
    assert _resolve_worker_count(10, 6) == 6
    assert _resolve_worker_count(3, 6) == 3
    assert _resolve_worker_count(5, 0) == 1

    monkeypatch.setattr(os, "cpu_count", lambda: None)
    assert _resolve_worker_count(5, None) == 1


def test_compress_parallel_speedup(tmp_path, monkeypatch):
    files = []
    for i in range(8):
        p = tmp_path / f"doc_{i}.pdf"
        p.write_bytes(b"%PDF-1.4\n")
        files.append(str(p))

    lock = threading.Lock()
    active = 0
    peak = 0

    def fake_popen(cmd, **kwargs):
        out_path = _extract_output_path(cmd)

        class FakeProc:
            def __init__(self):
                self.returncode = 0

            def poll(self):
                return self.returncode

            def communicate(self, timeout=None):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                try:
                    time.sleep(0.12)
                    out_path.write_bytes(b"%PDF-1.4\ncompressed\n")
                    return (b"", b"")
                finally:
                    with lock:
                        active -= 1

            def kill(self):
                self.returncode = -9

        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    compressor_serial = GhostscriptCompressor()
    t0 = time.perf_counter()
    serial_out = compressor_serial.compress(files, "/ebook", gs_path=sys.executable, max_workers=1)
    serial_elapsed = time.perf_counter() - t0

    peak = 0
    compressor_parallel = GhostscriptCompressor()
    t1 = time.perf_counter()
    parallel_out = compressor_parallel.compress(files, "/ebook", gs_path=sys.executable, max_workers=4)
    parallel_elapsed = time.perf_counter() - t1

    assert len(serial_out) == 8
    assert parallel_out == serial_out
    assert peak >= 2, f"预期并发执行，实际峰值并发为 {peak}"
    assert parallel_elapsed < serial_elapsed * 0.65, (
        f"并行耗时 ({parallel_elapsed:.3f}s) 未显著低于串行耗时 ({serial_elapsed:.3f}s)"
    )


def test_compress_stop_terminates_multiple_active_processes(tmp_path, monkeypatch):
    files = []
    for i in range(6):
        p = tmp_path / f"block_{i}.pdf"
        p.write_bytes(b"%PDF-1.4\n")
        files.append(str(p))

    spawn_lock = threading.Lock()
    spawned = []
    three_running = threading.Event()

    class BlockingProc:
        def __init__(self):
            self._killed = threading.Event()
            self.kill_calls = 0
            self.returncode = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            self._killed.wait(timeout=5)
            if self.returncode is None:
                self.returncode = -9
            return (b"", b"terminated")

        def kill(self):
            self.kill_calls += 1
            self.returncode = -9
            self._killed.set()

    def fake_popen(cmd, **kwargs):
        proc = BlockingProc()
        with spawn_lock:
            spawned.append(proc)
            if len(spawned) >= 3:
                three_running.set()
        return proc

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    compressor = GhostscriptCompressor()
    logs, finished_events = [], []
    compressor.log.connect(logs.append)
    compressor.finished.connect(lambda ok, fail: finished_events.append((ok, fail)))

    def trigger_stop():
        assert three_running.wait(timeout=5), "等待 3 个并发子进程启动超时"
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with compressor._process_lock:
                if len(compressor._active_processes) >= 3:
                    break
            time.sleep(0.01)
        compressor.stop()

    stopper = threading.Thread(target=trigger_stop)
    stopper.start()
    produced = compressor.compress(files, "/screen", gs_path=sys.executable, max_workers=3)
    stopper.join(timeout=5)

    assert produced == []
    assert len(spawned) == 3, f"取消后不应继续启动剩余文件，实际启动 {len(spawned)} 个"
    assert all(p.kill_calls >= 1 for p in spawned), "所有活跃子进程都应被终止"
    assert logs.count("任务停止") == 1, f"停止日志应只发射一次，实际日志: {logs}"
    assert finished_events == [(0, 0)]
    assert len(compressor._active_processes) == 0


def test_compress_concurrent_output_dir_creation(tmp_path, monkeypatch):
    shared_dir = tmp_path / "batch_dir"
    shared_dir.mkdir()
    files = []
    for i in range(4):
        p = shared_dir / f"same_dir_{i}.pdf"
        p.write_bytes(b"%PDF-1.4\n")
        files.append(str(p))

    barrier = threading.Barrier(4, timeout=5)
    real_makedirs = os.makedirs

    def synchronized_makedirs(name, mode=0o777, exist_ok=False):
        if Path(name).name == "Compressed":
            barrier.wait()
        return real_makedirs(name, mode=mode, exist_ok=exist_ok)

    def fake_popen(cmd, **kwargs):
        out_path = _extract_output_path(cmd)
        out_path.write_bytes(b"%PDF-1.4\ncompressed\n")
        proc = MagicMock()
        proc.communicate.return_value = (b"", b"")
        proc.returncode = 0
        proc.poll.return_value = 0
        return proc

    monkeypatch.setattr(os, "makedirs", synchronized_makedirs)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    compressor = GhostscriptCompressor()
    finished_events = []
    compressor.finished.connect(lambda ok, fail: finished_events.append((ok, fail)))

    produced = compressor.compress(files, "/ebook", gs_path=sys.executable, max_workers=4)

    assert finished_events == [(4, 0)]
    assert len(produced) == 4
    assert all(Path(p).exists() for p in produced)


def test_compress_handles_subprocess_timeout(tmp_path, monkeypatch):
    ok_pdf = tmp_path / "ok.pdf"
    slow_pdf = tmp_path / "slow.pdf"
    ok_pdf.write_bytes(b"%PDF-1.4\n")
    slow_pdf.write_bytes(b"%PDF-1.4\n")

    timed_out_proc = MagicMock()
    timed_out_proc.communicate.side_effect = [
        subprocess.TimeoutExpired(cmd=["gs"], timeout=60),
        (b"", b""),
    ]
    timed_out_proc.poll.return_value = None

    def fake_popen(cmd, **kwargs):
        out_path = _extract_output_path(cmd)
        if "slow_compressed.pdf" in out_path.name:
            return timed_out_proc
        out_path.write_bytes(b"%PDF-1.4\ncompressed\n")
        proc = MagicMock()
        proc.communicate.return_value = (b"", b"")
        proc.returncode = 0
        proc.poll.return_value = 0
        return proc

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    compressor = GhostscriptCompressor()
    logs, finished_events = [], []
    compressor.log.connect(logs.append)
    compressor.finished.connect(lambda ok, fail: finished_events.append((ok, fail)))

    produced = compressor.compress(
        [str(ok_pdf), str(slow_pdf)],
        "/ebook",
        gs_path=sys.executable,
        max_workers=2,
    )

    assert finished_events == [(1, 1)]
    assert len(produced) == 1
    assert Path(produced[0]).name == "ok_compressed.pdf"
    timed_out_proc.kill.assert_called_once()
    assert timed_out_proc.communicate.call_count == 2
    assert any("超时" in m and "slow.pdf" in m for m in logs)
    assert len(compressor._active_processes) == 0


def test_compress_preserves_deterministic_input_order_and_coordinating_thread_signals(tmp_path, monkeypatch):
    delays = {"a.pdf": 0.16, "b.pdf": 0.11, "c.pdf": 0.06, "d.pdf": 0.01}
    files = []
    for name in delays:
        p = tmp_path / name
        p.write_bytes(b"%PDF-1.4\n")
        files.append(str(p))

    completion_order = []
    order_lock = threading.Lock()

    def fake_popen(cmd, **kwargs):
        out_path = _extract_output_path(cmd)
        src_name = Path(cmd[-1]).name

        class DelayedProc:
            def __init__(self):
                self.returncode = 0

            def poll(self):
                return self.returncode

            def communicate(self, timeout=None):
                time.sleep(delays[src_name])
                out_path.write_bytes(b"%PDF-1.4\ncompressed\n")
                with order_lock:
                    completion_order.append(src_name)
                return (b"", b"")

            def kill(self):
                self.returncode = -9

        return DelayedProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    coord_tid = threading.get_ident()
    signal_tids = []
    progress_events = []
    finished_events = []

    compressor = GhostscriptCompressor()
    compressor.progress.connect(
        lambda curr, total, name: (
            signal_tids.append(threading.get_ident()),
            progress_events.append((curr, total, name)),
        )
    )
    compressor.log.connect(lambda _msg: signal_tids.append(threading.get_ident()))
    compressor.finished.connect(
        lambda ok, fail: (
            signal_tids.append(threading.get_ident()),
            finished_events.append((ok, fail)),
        )
    )

    produced = compressor.compress(files, "/ebook", gs_path=sys.executable, max_workers=4)

    assert completion_order[0] != "a.pdf", f"预期乱序完成，实际完成顺序: {completion_order}"
    assert [Path(p).name for p in produced] == [
        "a_compressed.pdf",
        "b_compressed.pdf",
        "c_compressed.pdf",
        "d_compressed.pdf",
    ]
    assert [c for c, _, _ in progress_events] == [1, 2, 3, 4]
    assert all(total == 4 for _, total, _ in progress_events)
    assert finished_events == [(4, 0)]
    assert signal_tids and all(tid == coord_tid for tid in signal_tids), (
        "所有信号应仅在协调线程中发射"
    )

