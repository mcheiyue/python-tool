"""PDFPageRenderer 批量 Ghostscript 渲染与 PyMuPDF 延迟回退单元测试。"""
import builtins
import os
import subprocess
import threading
import time

import pytest
from PIL import Image
from pypdf import PdfWriter

import core.features.pdf.pdf_page_renderer as renderer_mod
from core.features.pdf.pdf_page_renderer import PDFPageRenderer


def _make_pdf(path, pages: int) -> str:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    with open(path, "wb") as f:
        writer.write(f)
    return str(path)


def _extract_arg_value(cmd, prefix: str) -> str:
    for item in cmd:
        if item.startswith(prefix):
            return item[len(prefix):]
    raise AssertionError(f"命令中缺少参数 {prefix}: {cmd}")


def _fake_gs_popen_factory(spawn_log, *, fail_after_pages=None, block_event=None):
    """构造模拟 Ghostscript 批量输出的 subprocess.Popen。"""

    class FakeProcess:
        def __init__(self, cmd, **kwargs):
            self.cmd = cmd
            self.terminated = False
            self.returncode = None
            spawn_log.append(self)

            first_page = int(_extract_arg_value(cmd, "-dFirstPage="))
            last_page = int(_extract_arg_value(cmd, "-dLastPage="))
            output_pattern = _extract_arg_value(cmd, "-sOutputFile=").replace("%%", "%")
            self._page_count = last_page - first_page + 1
            self._output_pattern = output_pattern

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = -15
            if block_event is not None:
                block_event.set()

        def communicate(self):
            if block_event is not None:
                # 阻塞等待外部 stop() 中断
                block_event.wait(timeout=5.0)
                if self.terminated:
                    return b"", b"terminated"

            pages_to_write = (
                min(self._page_count, fail_after_pages)
                if fail_after_pages is not None
                else self._page_count
            )
            for idx in range(1, pages_to_write + 1):
                out_path = self._output_pattern % idx
                Image.new("RGB", (16, 16), (idx * 30 % 255, 100, 180)).save(out_path, format="PNG")

            if fail_after_pages is not None:
                self.returncode = 1
                return b"", b"simulated mid-range gs failure"

            self.returncode = 0
            return b"", b""

    return FakeProcess


def _enable_fake_gs(renderer: PDFPageRenderer, monkeypatch):
    monkeypatch.setattr(renderer, "is_gs_available", lambda: True)
    monkeypatch.setattr(renderer.gs_tool, "get_path", lambda: "/fake/gs")


def test_render_all_batches_ghostscript_in_single_process_and_skips_fitz_open(tmp_path, monkeypatch):
    """多页 PDF 启用 Ghostscript 时应仅启动一次子进程，且跳过 fitz.open。"""
    src = _make_pdf(tmp_path / "batch.pdf", 5)
    out = tmp_path / "out"
    renderer = PDFPageRenderer()
    _enable_fake_gs(renderer, monkeypatch)

    spawns = []
    monkeypatch.setattr(subprocess, "Popen", _fake_gs_popen_factory(spawns))

    def fail_single_page(*args, **kwargs):
        raise AssertionError("render_all 应走批量 render_range_with_ghostscript，而非逐页 render_with_ghostscript")

    monkeypatch.setattr(renderer, "render_with_ghostscript", fail_single_page)

    if renderer_mod.pymupdf is not None:
        def fail_pymupdf_open(*args, **kwargs):
            raise AssertionError("Ghostscript 成功路径不应调用 pymupdf.open")

        monkeypatch.setattr(renderer_mod.pymupdf, "open", fail_pymupdf_open)

    logs, progress_events, finished_events = [], [], []
    renderer.render_all(
        [src],
        str(out),
        dpi=150,
        output_format="png",
        use_ghostscript=True,
        on_log=logs.append,
        on_progress=lambda c, t, m: progress_events.append((c, t, m)),
        on_finished=lambda ok, fail: finished_events.append((ok, fail)),
    )

    assert len(spawns) == 1, f"5 页 PDF 应仅启动 1 个 Ghostscript 进程，实得 {len(spawns)}"
    cmd = spawns[0].cmd
    assert "-dFirstPage=1" in cmd and "-dLastPage=5" in cmd
    assert finished_events == [(1, 0)]
    assert progress_events[0][:2] == (0, 1)
    assert progress_events[-1] == (1, 1, "完成")

    out_dir = out / "batch_pages"
    names = sorted(p.name for p in out_dir.iterdir())
    assert names == [f"page_{i:04d}.png" for i in range(1, 6)]
    for i in range(1, 6):
        assert any(f"第 {i} 页 -> page_{i:04d}.png" in line for line in logs)


def test_render_all_ghostscript_page_range_preserves_one_based_naming(tmp_path, monkeypatch):
    """page_range=(1, 3) 应通过暂存重命名产出 page_0002.png、page_0003.png 且无残留暂存文件。"""
    src = _make_pdf(tmp_path / "range.pdf", 4)
    out = tmp_path / "out"
    renderer = PDFPageRenderer()
    _enable_fake_gs(renderer, monkeypatch)

    spawns = []
    monkeypatch.setattr(subprocess, "Popen", _fake_gs_popen_factory(spawns))

    if renderer_mod.pymupdf is not None:
        monkeypatch.setattr(
            renderer_mod.pymupdf,
            "open",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不应调用 pymupdf.open")),
        )

    events = []
    renderer.render_all(
        [src],
        str(out),
        dpi=150,
        output_format="png",
        page_range=(1, 3),
        use_ghostscript=True,
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(1, 0)]
    assert len(spawns) == 1
    assert "-dFirstPage=2" in spawns[0].cmd
    assert "-dLastPage=3" in spawns[0].cmd

    out_dir = out / "range_pages"
    names = sorted(p.name for p in out_dir.iterdir())
    assert names == ["page_0002.png", "page_0003.png"], f"命名或残留文件异常: {names}"


def test_render_all_ghostscript_webp_converts_and_cleans_staging(tmp_path, monkeypatch):
    """output_format='webp' 应先暂存 PNG，再批量转换为有效 WEBP 并清理暂存 PNG。"""
    src = _make_pdf(tmp_path / "webp_doc.pdf", 3)
    out = tmp_path / "out"
    renderer = PDFPageRenderer()
    _enable_fake_gs(renderer, monkeypatch)

    spawns = []
    monkeypatch.setattr(subprocess, "Popen", _fake_gs_popen_factory(spawns))

    events = []
    renderer.render_all(
        [src],
        str(out),
        dpi=150,
        output_format="webp",
        page_range=(1, 3),
        use_ghostscript=True,
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(1, 0)]
    assert len(spawns) == 1
    assert "-sDEVICE=png16m" in spawns[0].cmd

    out_dir = out / "webp_doc_pages"
    names = sorted(p.name for p in out_dir.iterdir())
    assert names == ["page_0002.webp", "page_0003.webp"], f"WebP 产物或残留文件异常: {names}"
    for name in names:
        with Image.open(out_dir / name) as img:
            assert img.format == "WEBP"


def test_render_all_ghostscript_failure_cleans_staging_and_falls_back_to_pymupdf(tmp_path, monkeypatch):
    """Ghostscript 中途失败时，应清理所有暂存文件并延迟回退到 PyMuPDF 完成渲染。"""
    if not PDFPageRenderer.is_available():
        pytest.skip("PyMuPDF 缺失")

    src = _make_pdf(tmp_path / "fallback.pdf", 4)
    out = tmp_path / "out"
    renderer = PDFPageRenderer()
    _enable_fake_gs(renderer, monkeypatch)

    spawns = []
    # 只产出 1 个暂存文件后以非零状态码失败
    monkeypatch.setattr(subprocess, "Popen", _fake_gs_popen_factory(spawns, fail_after_pages=1))

    orig_pymupdf_open = renderer_mod.pymupdf.open
    pymupdf_open_calls = []

    def spy_pymupdf_open(*args, **kwargs):
        pymupdf_open_calls.append(args)
        return orig_pymupdf_open(*args, **kwargs)

    monkeypatch.setattr(renderer_mod.pymupdf, "open", spy_pymupdf_open)

    events = []
    renderer.render_all(
        [src],
        str(out),
        dpi=72,
        output_format="png",
        page_range=(1, 4),
        use_ghostscript=True,
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert len(spawns) == 1
    assert len(pymupdf_open_calls) == 1, "失败后应延迟打开一次 pymupdf.open 进行回退"
    assert events == [(1, 0)]

    out_dir = out / "fallback_pages"
    names = sorted(p.name for p in out_dir.iterdir())
    assert names == ["page_0002.png", "page_0003.png", "page_0004.png"]
    assert not any(name.startswith(".gs_stage_") for name in names)


def test_render_range_webp_missing_pillow_cleans_staging(tmp_path, monkeypatch):
    """WebP 转换缺少 Pillow 时应清理暂存文件并返回 False。"""
    src = _make_pdf(tmp_path / "no_pil.pdf", 2)
    out_dir = tmp_path / "out_pages"
    renderer = PDFPageRenderer()
    _enable_fake_gs(renderer, monkeypatch)

    spawns = []
    monkeypatch.setattr(subprocess, "Popen", _fake_gs_popen_factory(spawns))

    orig_import = builtins.__import__

    def block_pil_import(name, *args, **kwargs):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("simulated missing Pillow")
        return orig_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", block_pil_import)

    logs = []
    ok = renderer.render_range_with_ghostscript(
        src, 0, 2, str(out_dir), dpi=72, output_format="webp", on_log=logs.append
    )

    assert ok is False
    assert any("Pillow" in line for line in logs)
    assert list(out_dir.iterdir()) == [], f"失败后不应残留暂存文件: {list(out_dir.iterdir())}"


def test_stop_terminates_active_batch_ghostscript_process(tmp_path, monkeypatch):
    """stop() 应立即终止正在运行的批量 Ghostscript 子进程，且不回退 PyMuPDF。"""
    src = _make_pdf(tmp_path / "cancel.pdf", 5)
    out = tmp_path / "out"
    renderer = PDFPageRenderer()
    _enable_fake_gs(renderer, monkeypatch)

    spawns = []
    block_event = threading.Event()
    monkeypatch.setattr(
        subprocess, "Popen", _fake_gs_popen_factory(spawns, block_event=block_event)
    )

    if renderer_mod.pymupdf is not None:
        monkeypatch.setattr(
            renderer_mod.pymupdf,
            "open",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("被 stop() 取消后不应回退 PyMuPDF")),
        )

    events = []
    worker = threading.Thread(
        target=renderer.render_all,
        args=([src], str(out)),
        kwargs={
            "dpi": 150,
            "output_format": "png",
            "page_range": (1, 5),
            "use_ghostscript": True,
            "on_finished": lambda ok, fail: events.append((ok, fail)),
        },
    )
    worker.start()

    # 等待子进程启动并登记到 renderer._active_process
    deadline = time.monotonic() + 3.0
    while not spawns and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(spawns) == 1

    renderer.stop()
    worker.join(timeout=5.0)

    assert not worker.is_alive(), "调用 stop() 后渲染线程应及时退出"
    assert spawns[0].terminated is True, "stop() 应调用活动子进程的 terminate()"
    assert renderer._active_process is None
    assert events == [(0, 1)]
    out_dir = out / "cancel_pages"
    assert not out_dir.exists() or not any(p.name.startswith(".gs_stage_") for p in out_dir.iterdir())


def test_real_ghostscript_batch_range_and_webp_when_installed(tmp_path, monkeypatch):
    """本机安装 Ghostscript 时端到端验证单进程批量渲染、1-based 命名与 WebP 转换。"""
    renderer = PDFPageRenderer()
    if not renderer.is_gs_available():
        pytest.skip("Ghostscript 未装")

    src = _make_pdf(tmp_path / "real_gs.pdf", 4)
    out_png = tmp_path / "out_png"
    out_webp = tmp_path / "out_webp"

    orig_popen = subprocess.Popen
    spawn_count = 0

    def counting_popen(*args, **kwargs):
        nonlocal spawn_count
        spawn_count += 1
        return orig_popen(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", counting_popen)

    events_png = []
    renderer.render_all(
        [src],
        str(out_png),
        dpi=72,
        output_format="png",
        page_range=(1, 3),
        use_ghostscript=True,
        on_finished=lambda ok, fail: events_png.append((ok, fail)),
    )
    assert spawn_count == 1
    assert events_png == [(1, 0)]
    png_dir = out_png / "real_gs_pages"
    assert sorted(p.name for p in png_dir.iterdir()) == ["page_0002.png", "page_0003.png"]

    spawn_count = 0
    events_webp = []
    renderer.render_all(
        [src],
        str(out_webp),
        dpi=72,
        output_format="webp",
        page_range=(0, 2),
        use_ghostscript=True,
        on_finished=lambda ok, fail: events_webp.append((ok, fail)),
    )
    assert spawn_count == 1
    assert events_webp == [(1, 0)]
    webp_dir = out_webp / "real_gs_pages"
    assert sorted(p.name for p in webp_dir.iterdir()) == ["page_0001.webp", "page_0002.webp"]
    for name in ("page_0001.webp", "page_0002.webp"):
        with Image.open(webp_dir / name) as img:
            assert img.format == "WEBP"


def test_resolve_worker_count_bounds_by_cpu_count_and_override(monkeypatch):
    """_resolve_worker_count 应受任务数、CPU 核数与 max_workers 上限共同约束。"""
    resolve = renderer_mod._resolve_worker_count
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    assert resolve(10, None) == 4
    assert resolve(2, None) == 2
    assert resolve(10, 2) == 2
    assert resolve(10, 6) == 6
    assert resolve(3, 6) == 3
    assert resolve(5, 0) == 1
    assert resolve(0, 4) == 1

    monkeypatch.setattr(os, "cpu_count", lambda: None)
    assert resolve(5, None) == 1


def test_render_all_checks_gs_availability_once_per_batch(tmp_path, monkeypatch):
    """render_all 每批次应仅调用一次 is_gs_available()，而非按文件重复检查。"""
    files = [_make_pdf(tmp_path / f"doc_{i}.pdf", 2) for i in range(5)]
    out = tmp_path / "out"
    renderer = PDFPageRenderer()

    gs_check_calls = 0

    def spy_is_gs_available():
        nonlocal gs_check_calls
        gs_check_calls += 1
        return True

    monkeypatch.setattr(renderer, "is_gs_available", spy_is_gs_available)
    monkeypatch.setattr(renderer.gs_tool, "get_path", lambda: "/fake/gs")

    spawns = []
    monkeypatch.setattr(subprocess, "Popen", _fake_gs_popen_factory(spawns))

    events = []
    renderer.render_all(
        files,
        str(out),
        dpi=72,
        output_format="png",
        use_ghostscript=True,
        max_workers=3,
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert gs_check_calls == 1, f"每批次应仅调用 1 次 is_gs_available()，实得 {gs_check_calls}"
    assert events == [(5, 0)]
    assert len(spawns) == 5


def test_render_all_ghostscript_parallel_multi_file_speedup_and_counts(tmp_path, monkeypatch):
    """多文件 Ghostscript 渲染应并发执行、加速明显，并准确汇总成功与失败计数。"""
    valid_files = [_make_pdf(tmp_path / f"gs_{i}.pdf", 2) for i in range(6)]
    invalid_file = str(tmp_path / "not_a_pdf.txt")
    missing_file = str(tmp_path / "missing.pdf")
    batch_files = valid_files + [invalid_file, missing_file]

    lock = threading.Lock()
    active = 0
    peak = 0

    def timed_fake_popen(cmd, **kwargs):
        first_page = int(_extract_arg_value(cmd, "-dFirstPage="))
        last_page = int(_extract_arg_value(cmd, "-dLastPage="))
        output_pattern = _extract_arg_value(cmd, "-sOutputFile=").replace("%%", "%")
        page_count = last_page - first_page + 1

        class TimedProc:
            def __init__(self):
                self.returncode = None

            def poll(self):
                return self.returncode

            def terminate(self):
                self.returncode = -15

            def communicate(self):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                try:
                    time.sleep(0.1)
                    for idx in range(1, page_count + 1):
                        out_path = output_pattern % idx
                        Image.new("RGB", (16, 16), (idx * 40 % 255, 120, 200)).save(out_path, format="PNG")
                    self.returncode = 0
                    return b"", b""
                finally:
                    with lock:
                        active -= 1

        return TimedProc()

    monkeypatch.setattr(subprocess, "Popen", timed_fake_popen)

    renderer_serial = PDFPageRenderer()
    _enable_fake_gs(renderer_serial, monkeypatch)
    serial_out = tmp_path / "serial_out"
    serial_events = []
    t0 = time.perf_counter()
    renderer_serial.render_all(
        batch_files,
        str(serial_out),
        dpi=72,
        output_format="png",
        use_ghostscript=True,
        max_workers=1,
        on_finished=lambda ok, fail: serial_events.append((ok, fail)),
    )
    serial_elapsed = time.perf_counter() - t0

    peak = 0
    renderer_parallel = PDFPageRenderer()
    _enable_fake_gs(renderer_parallel, monkeypatch)
    parallel_out = tmp_path / "parallel_out"
    parallel_events = []
    progress_events = []
    t1 = time.perf_counter()
    renderer_parallel.render_all(
        batch_files,
        str(parallel_out),
        dpi=72,
        output_format="png",
        use_ghostscript=True,
        max_workers=3,
        on_progress=lambda c, t, m: progress_events.append((c, t, m)),
        on_finished=lambda ok, fail: parallel_events.append((ok, fail)),
    )
    parallel_elapsed = time.perf_counter() - t1

    assert serial_events == [(6, 2)]
    assert parallel_events == [(6, 2)]
    assert peak >= 2, f"预期并发执行，实际峰值并发为 {peak}"
    assert parallel_elapsed < serial_elapsed * 0.7, (
        f"并行耗时 ({parallel_elapsed:.3f}s) 未显著低于串行耗时 ({serial_elapsed:.3f}s)"
    )
    assert progress_events[0][:2] == (0, 8)
    assert progress_events[-1] == (8, 8, "完成")
    # 进度计数应单调递增
    progress_counts = [c for c, _, _ in progress_events]
    assert progress_counts == sorted(progress_counts)

    for i in range(6):
        s_dir = serial_out / f"gs_{i}_pages"
        p_dir = parallel_out / f"gs_{i}_pages"
        s_names = sorted(p.name for p in s_dir.iterdir())
        p_names = sorted(p.name for p in p_dir.iterdir())
        assert p_names == s_names == ["page_0001.png", "page_0002.png"]


def test_render_all_pymupdf_parallel_multi_file_isolated_handles_and_webp(tmp_path):
    """多文件 PyMuPDF 并发渲染应隔离文档句柄、产出一致结果并支持 WebP 输出。"""
    if not PDFPageRenderer.is_available():
        pytest.skip("PyMuPDF 缺失")

    files = [_make_pdf(tmp_path / f"fitz_{i}.pdf", 3) for i in range(4)]
    missing = str(tmp_path / "absent.pdf")

    serial_out = tmp_path / "serial_fitz"
    parallel_out = tmp_path / "parallel_fitz"
    serial_events, parallel_events = [], []

    PDFPageRenderer().render_all(
        files + [missing],
        str(serial_out),
        dpi=72,
        output_format="webp",
        use_ghostscript=False,
        max_workers=1,
        on_finished=lambda ok, fail: serial_events.append((ok, fail)),
    )
    PDFPageRenderer().render_all(
        files + [missing],
        str(parallel_out),
        dpi=72,
        output_format="webp",
        use_ghostscript=False,
        max_workers=4,
        on_finished=lambda ok, fail: parallel_events.append((ok, fail)),
    )

    assert serial_events == [(4, 1)]
    assert parallel_events == [(4, 1)]
    for i in range(4):
        s_dir = serial_out / f"fitz_{i}_pages"
        p_dir = parallel_out / f"fitz_{i}_pages"
        expected = ["page_0001.webp", "page_0002.webp", "page_0003.webp"]
        assert sorted(p.name for p in s_dir.iterdir()) == expected
        assert sorted(p.name for p in p_dir.iterdir()) == expected
        for name in expected:
            with Image.open(p_dir / name) as img:
                assert img.format == "WEBP"


def test_stop_terminates_multiple_concurrent_ghostscript_processes_and_cancels_pending(tmp_path, monkeypatch):
    """stop() 应立即终止全部运行中的并发 Ghostscript 进程、取消待执行任务、跳过 PyMuPDF 回退并清理暂存文件。"""
    files = [_make_pdf(tmp_path / f"cancel_{i}.pdf", 3) for i in range(6)]
    out = tmp_path / "out"
    renderer = PDFPageRenderer()
    _enable_fake_gs(renderer, monkeypatch)

    if renderer_mod.pymupdf is not None:
        monkeypatch.setattr(
            renderer_mod.pymupdf,
            "open",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("被 stop() 取消后不应回退 PyMuPDF")),
        )

    spawn_lock = threading.Lock()
    spawned = []
    three_started = threading.Event()

    class BlockingProc:
        def __init__(self, cmd, **kwargs):
            self.cmd = cmd
            self._stopped = threading.Event()
            self.terminated = False
            self.returncode = None
            output_pattern = _extract_arg_value(cmd, "-sOutputFile=").replace("%%", "%")
            # 模拟已落盘一个暂存文件，验证取消后会被清理
            self._staged_sample = output_pattern % 1
            Image.new("RGB", (8, 8), (10, 20, 30)).save(self._staged_sample, format="PNG")
            with spawn_lock:
                spawned.append(self)
                if len(spawned) >= 3:
                    three_started.set()

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = -15
            self._stopped.set()

        def communicate(self):
            self._stopped.wait(timeout=5.0)
            if self.returncode is None:
                self.returncode = -15
            return b"", b"terminated"

    monkeypatch.setattr(subprocess, "Popen", BlockingProc)

    logs, events = [], []
    worker = threading.Thread(
        target=renderer.render_all,
        args=(files, str(out)),
        kwargs={
            "dpi": 72,
            "output_format": "webp",
            "use_ghostscript": True,
            "max_workers": 3,
            "on_log": logs.append,
            "on_finished": lambda ok, fail: events.append((ok, fail)),
        },
    )
    worker.start()

    assert three_started.wait(timeout=5.0), "等待 3 个并发 Ghostscript 进程启动超时"
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        with renderer._process_lock:
            if len(renderer._active_processes) >= 3:
                break
        time.sleep(0.01)

    renderer.stop()
    worker.join(timeout=5.0)

    assert not worker.is_alive(), "调用 stop() 后渲染线程应及时退出"
    assert len(spawned) == 3, f"取消后不应启动剩余待处理文件，实际启动 {len(spawned)} 个"
    assert all(proc.terminated for proc in spawned), "所有活跃子进程都应被 terminate()"
    assert len(renderer._active_processes) == 0
    assert renderer._active_process is None
    assert logs.count("任务已停止") == 1, f"停止日志应仅记录一次，实际: {logs}"
    assert events == [(0, 3)]

    for i in range(6):
        out_dir = out / f"cancel_{i}_pages"
        if out_dir.exists():
            assert not any(p.name.startswith(".gs_stage_") for p in out_dir.iterdir()), (
                f"取消后不应残留暂存文件: {list(out_dir.iterdir())}"
            )


def test_render_range_webp_parallel_conversion_and_cleanup(tmp_path, monkeypatch):
    """render_range_with_ghostscript 应并发将暂存 PNG 转为 WebP 并清理全部 .gs_stage_* 文件。"""
    src = _make_pdf(tmp_path / "webp_parallel.pdf", 8)
    out_dir = tmp_path / "out_pages"
    renderer = PDFPageRenderer()
    _enable_fake_gs(renderer, monkeypatch)

    spawns = []
    monkeypatch.setattr(subprocess, "Popen", _fake_gs_popen_factory(spawns))

    orig_save = Image.Image.save
    lock = threading.Lock()
    active = 0
    peak = 0

    def tracked_save(self, fp, format=None, **params):
        nonlocal active, peak
        if format == "WEBP":
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                time.sleep(0.06)
                return orig_save(self, fp, format=format, **params)
            finally:
                with lock:
                    active -= 1
        return orig_save(self, fp, format=format, **params)

    monkeypatch.setattr(Image.Image, "save", tracked_save)

    ok = renderer.render_range_with_ghostscript(
        src,
        0,
        8,
        str(out_dir),
        dpi=72,
        output_format="webp",
        webp_max_workers=4,
    )

    assert ok is True
    assert len(spawns) == 1
    assert peak >= 2, f"预期 WebP 转换并发执行，实际峰值并发为 {peak}"
    names = sorted(p.name for p in out_dir.iterdir())
    assert names == [f"page_{i:04d}.webp" for i in range(1, 9)]
    for name in names:
        with Image.open(out_dir / name) as img:
            assert img.format == "WEBP"


def test_render_range_webp_parallel_failure_cleans_all_staging(tmp_path, monkeypatch):
    """并发 WebP 转换中途失败时应取消剩余任务并清理全部 .gs_stage_* 暂存文件。"""
    src = _make_pdf(tmp_path / "webp_fail.pdf", 6)
    out_dir = tmp_path / "out_pages"
    renderer = PDFPageRenderer()
    _enable_fake_gs(renderer, monkeypatch)

    spawns = []
    monkeypatch.setattr(subprocess, "Popen", _fake_gs_popen_factory(spawns))

    orig_save = Image.Image.save

    def failing_webp_save(self, fp, format=None, **params):
        if format == "WEBP" and str(fp).endswith("page_0003.webp"):
            raise OSError("simulated webp write failure")
        return orig_save(self, fp, format=format, **params)

    monkeypatch.setattr(Image.Image, "save", failing_webp_save)

    logs = []
    ok = renderer.render_range_with_ghostscript(
        src,
        0,
        6,
        str(out_dir),
        dpi=72,
        output_format="webp",
        webp_max_workers=3,
        on_log=logs.append,
    )

    assert ok is False
    assert any("WebP 转换失败" in line for line in logs)
    assert not any(p.name.startswith(".gs_stage_") for p in out_dir.iterdir()), (
        f"WebP 转换失败后不应残留暂存文件: {list(out_dir.iterdir())}"
    )

