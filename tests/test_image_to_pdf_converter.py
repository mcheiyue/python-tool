"""ImageToPdfConverter 并发线程池、滑动窗口预取、回调线程安全与取消语义测试。"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image
from pypdf import PdfReader

import core.features.pdf.image_to_pdf_converter as converter_mod
from core.features.pdf.image_to_pdf_converter import ImageToPdfConverter


def _make_image(path, mode="RGB", size=(48, 36), color=(20, 120, 210), fmt="PNG", **kwargs):
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new(mode, size, color)
    img.save(path, format=fmt, **kwargs)
    return str(path)


def _extract_first_xobject_bytes(page) -> bytes:
    xobjects = page["/Resources"]["/XObject"].get_object()
    image_ref = next(iter(xobjects.values()))
    return image_ref.get_object().get_data()


def test_resolve_worker_count_bounds(monkeypatch):
    monkeypatch.setattr(converter_mod.os, "cpu_count", lambda: 16)
    assert ImageToPdfConverter._resolve_worker_count(1, None) == 1
    assert ImageToPdfConverter._resolve_worker_count(2, None) == 2
    assert ImageToPdfConverter._resolve_worker_count(10, None) == 4
    assert ImageToPdfConverter._resolve_worker_count(10, 6) == 6
    assert ImageToPdfConverter._resolve_worker_count(3, 6) == 3
    assert ImageToPdfConverter._resolve_worker_count(10, 1) == 1
    assert ImageToPdfConverter._resolve_worker_count(10, 0) == 1

    monkeypatch.setattr(converter_mod.os, "cpu_count", lambda: None)
    assert ImageToPdfConverter._resolve_worker_count(10, None) == 1


@pytest.mark.parametrize("merge", [True, False])
def test_single_image_or_single_worker_skips_thread_pool_executor(tmp_path, monkeypatch, merge):
    img1 = _make_image(tmp_path / "a.png", color=(255, 0, 0))
    img2 = _make_image(tmp_path / "b.png", color=(0, 255, 0))

    def forbid_executor(*args, **kwargs):
        raise AssertionError("单图或 max_workers=1 路径不应创建 ThreadPoolExecutor")

    monkeypatch.setattr(converter_mod, "ThreadPoolExecutor", forbid_executor)

    # 1) 单张图片（默认 max_workers=None）
    events_single = []
    out1 = tmp_path / "single_img.pdf" if merge else tmp_path / "out_single_img"
    ImageToPdfConverter().convert(
        [img1],
        str(out1),
        merge=merge,
        on_finished=lambda ok, msg: events_single.append((ok, msg)),
    )
    assert events_single and events_single[0][0] is True

    # 2) 多张图片但显式 max_workers=1
    events_one_worker = []
    out2 = tmp_path / "one_worker.pdf" if merge else tmp_path / "out_one_worker"
    ImageToPdfConverter().convert(
        [img1, img2],
        str(out2),
        merge=merge,
        max_workers=1,
        on_finished=lambda ok, msg: events_one_worker.append((ok, msg)),
    )
    assert events_one_worker and events_one_worker[0][0] is True


def test_single_mode_parallel_execution_and_deterministic_coordinator_callbacks(tmp_path, monkeypatch):
    paths = [
        _make_image(tmp_path / f"img_{i:02d}.png", color=(i * 30 % 255, 80, 160))
        for i in range(6)
    ]
    out_serial = tmp_path / "serial"
    out_parallel = tmp_path / "parallel"

    serial_logs = []
    serial_events = []
    ImageToPdfConverter().convert(
        paths,
        str(out_serial),
        merge=False,
        max_workers=1,
        on_log=serial_logs.append,
        on_finished=lambda ok, msg: serial_events.append((ok, msg)),
    )
    assert serial_events == [(True, "成功转换 6 个文件")]

    orig_read = ImageToPdfConverter._read_image_jpeg_payload
    lock = threading.Lock()
    active = 0
    peak_active = 0
    barrier = threading.Barrier(2)

    def tracked_read(self, path):
        nonlocal active, peak_active
        with lock:
            active += 1
            peak_active = max(peak_active, active)
        try:
            try:
                barrier.wait(timeout=1.5)
            except threading.BrokenBarrierError:
                pass
            return orig_read(self, path)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(ImageToPdfConverter, "_read_image_jpeg_payload", tracked_read)

    caller_thread_id = threading.get_ident()
    log_threads = set()
    finished_threads = set()
    parallel_logs = []
    parallel_events = []

    def record_log(msg):
        log_threads.add(threading.get_ident())
        parallel_logs.append(msg)

    def record_finished(ok, msg):
        finished_threads.add(threading.get_ident())
        parallel_events.append((ok, msg))

    ImageToPdfConverter().convert(
        paths,
        str(out_parallel),
        merge=False,
        max_workers=4,
        on_log=record_log,
        on_finished=record_finished,
    )

    assert peak_active >= 2, f"单图并行模式应并发执行，实际峰值并发={peak_active}"
    assert parallel_events == [(True, "成功转换 6 个文件")]
    assert log_threads == {caller_thread_id}, "on_log 必须仅在协调者线程触发"
    assert finished_threads == {caller_thread_id}, "on_finished 必须仅在协调者线程触发"
    assert parallel_logs == serial_logs, "并行单图模式日志顺序必须与单线程完全一致"
    for i in range(6):
        pdf_path = out_parallel / f"img_{i:02d}.pdf"
        assert pdf_path.exists()
        assert len(PdfReader(str(pdf_path)).pages) == 1


def test_single_mode_duplicate_output_basenames_serialize_last_writer_wins(tmp_path, monkeypatch):
    first_dup = _make_image(tmp_path / "dir_a" / "shared.png", color=(230, 20, 20))
    other = _make_image(tmp_path / "dir_a" / "other.png", color=(20, 220, 40))
    second_dup = _make_image(tmp_path / "dir_b" / "shared.png", color=(20, 40, 230))
    out_dir = tmp_path / "out"

    orig_read = ImageToPdfConverter._read_image_jpeg_payload
    dup_order = []
    dup_lock = threading.Lock()
    dup_active = 0
    dup_overlap = False

    def tracked_read(self, path):
        nonlocal dup_active, dup_overlap
        is_dup = str(path) in (first_dup, second_dup)
        if is_dup:
            with dup_lock:
                dup_active += 1
                if dup_active > 1:
                    dup_overlap = True
                dup_order.append(str(path))
            # 故意让第一张同名图更慢，确保若发生并发竞态就会覆写失序
            if str(path) == first_dup:
                time.sleep(0.05)
        try:
            return orig_read(self, path)
        finally:
            if is_dup:
                with dup_lock:
                    dup_active -= 1

    monkeypatch.setattr(ImageToPdfConverter, "_read_image_jpeg_payload", tracked_read)

    events = []
    ImageToPdfConverter().convert(
        [first_dup, other, second_dup],
        str(out_dir),
        merge=False,
        max_workers=4,
        on_finished=lambda ok, msg: events.append((ok, msg)),
    )

    assert events == [(True, "成功转换 3 个文件")]
    assert not dup_overlap, "同名输出 PDF 路径不得并发写入"
    assert dup_order == [first_dup, second_dup], "同名输出 PDF 必须严格按输入顺序串行执行"

    shared_pdf = out_dir / "shared.pdf"
    other_pdf = out_dir / "other.pdf"
    assert shared_pdf.exists() and other_pdf.exists()

    # 最终 shared.pdf 必须来自最后写入的 second_dup（蓝色）
    embedded = list(PdfReader(str(shared_pdf)).pages[0].images)[0].image.convert("RGB")
    px = embedded.getpixel((10, 10))
    assert px[2] > 200 and px[0] < 50, f"同名输出应为最后一张蓝色图覆盖结果，实得：{px}"


def test_single_mode_parallel_partial_failure_reports_exact_counts(tmp_path):
    good1 = _make_image(tmp_path / "good1.png", color=(255, 0, 0))
    good2 = _make_image(tmp_path / "good2.png", color=(0, 255, 0))
    bad1 = tmp_path / "bad1.png"
    bad1.write_bytes(b"corrupt")
    bad2 = str(tmp_path / "missing.png")

    logs = []
    events = []
    out_dir = tmp_path / "partial"
    ImageToPdfConverter().convert(
        [good1, str(bad1), good2, bad2],
        str(out_dir),
        merge=False,
        max_workers=4,
        on_log=logs.append,
        on_finished=lambda ok, msg: events.append((ok, msg)),
    )

    assert events == [(False, "成功 2 个，失败 2 个")]
    assert (out_dir / "good1.pdf").exists()
    assert (out_dir / "good2.pdf").exists()
    assert not (out_dir / "bad1.pdf").exists()
    assert not (out_dir / "missing.pdf").exists()
    assert any("bad1.png" in m and "失败" in m for m in logs)
    assert any("missing.png" in m and "失败" in m for m in logs)


def test_merge_mode_parity_between_1_and_4_workers_mixed_formats(tmp_path, monkeypatch):
    png_rgb = _make_image(tmp_path / "01_rgb.png", mode="RGB", size=(64, 48), color=(210, 30, 40), fmt="PNG")
    png_rgba = _make_image(
        tmp_path / "02_rgba.png", mode="RGBA", size=(80, 60), color=(20, 180, 50, 128), fmt="PNG"
    )
    webp_rgb = _make_image(tmp_path / "03_webp.webp", mode="RGB", size=(50, 70), color=(30, 60, 220), fmt="WEBP")
    jpg_base = _make_image(
        tmp_path / "04_base.jpg", mode="RGB", size=(96, 64), color=(180, 140, 20), fmt="JPEG", quality=92
    )
    paths = [png_rgb, png_rgba, webp_rgb, jpg_base]

    fixed_time = time.struct_time((2026, 1, 2, 3, 4, 5, 4, 2, 0))
    monkeypatch.setattr(converter_mod.time, "gmtime", lambda *args: fixed_time)

    out_1 = tmp_path / "merged_1.pdf"
    out_4 = tmp_path / "merged_4.pdf"

    logs_1, events_1 = [], []
    ImageToPdfConverter().convert(
        paths,
        str(out_1),
        merge=True,
        max_workers=1,
        on_log=logs_1.append,
        on_finished=lambda ok, msg: events_1.append((ok, msg)),
    )

    caller_thread_id = threading.get_ident()
    log_threads = set()
    finished_threads = set()
    logs_4, events_4 = [], []
    ImageToPdfConverter().convert(
        paths,
        str(out_4),
        merge=True,
        max_workers=4,
        on_log=lambda m: (log_threads.add(threading.get_ident()), logs_4.append(m)),
        on_finished=lambda ok, msg: (finished_threads.add(threading.get_ident()), events_4.append((ok, msg))),
    )

    assert events_1 == [(True, str(out_1))]
    assert events_4 == [(True, str(out_4))]
    assert log_threads == {caller_thread_id}
    assert finished_threads == {caller_thread_id}
    assert logs_4[:-1] == logs_1[:-1], "合并模式每页处理日志顺序必须与单线程一致"

    reader_1 = PdfReader(str(out_1))
    reader_4 = PdfReader(str(out_4))
    assert len(reader_1.pages) == len(reader_4.pages) == 4
    for idx in range(4):
        assert _extract_first_xobject_bytes(reader_1.pages[idx]) == _extract_first_xobject_bytes(
            reader_4.pages[idx]
        ), f"第 {idx + 1} 页嵌入图像字节与单线程不一致"
    assert out_1.stat().st_size == out_4.stat().st_size


def test_merge_mode_sliding_window_bounds_in_flight_futures(tmp_path, monkeypatch):
    paths = [
        _make_image(tmp_path / f"p_{i:02d}.png", color=((i * 20) % 255, 100, 150))
        for i in range(12)
    ]
    out_pdf = tmp_path / "windowed.pdf"

    max_workers = 2
    expected_limit = max_workers * 2  # 4
    in_flight = 0
    peak_in_flight = 0
    lock = threading.Lock()

    class TrackingExecutor(ThreadPoolExecutor):
        def submit(self, fn, *args, **kwargs):
            nonlocal in_flight, peak_in_flight
            with lock:
                in_flight += 1
                peak_in_flight = max(peak_in_flight, in_flight)

            fut = super().submit(fn, *args, **kwargs)

            def _decrement(_f):
                nonlocal in_flight
                with lock:
                    in_flight -= 1

            fut.add_done_callback(_decrement)
            return fut

    monkeypatch.setattr(converter_mod, "ThreadPoolExecutor", TrackingExecutor)

    events = []
    ImageToPdfConverter().convert(
        paths,
        str(out_pdf),
        merge=True,
        max_workers=max_workers,
        on_finished=lambda ok, msg: events.append((ok, msg)),
    )

    assert events == [(True, str(out_pdf))]
    assert len(PdfReader(str(out_pdf)).pages) == 12
    assert peak_in_flight <= expected_limit, (
        f"合并模式在途 futures 峰值 {peak_in_flight} 超过窗口上限 {expected_limit}"
    )


@pytest.mark.parametrize("merge", [True, False])
def test_parallel_baseline_rgb_jpeg_passthrough_preserved(tmp_path, monkeypatch, merge):
    paths = [
        _make_image(
            tmp_path / f"photo_{i}.jpg",
            mode="RGB",
            size=(64, 48),
            color=(30 + i * 40, 100, 200 - i * 30),
            fmt="JPEG",
            quality=90,
        )
        for i in range(4)
    ]
    raw_bytes_list = [open(p, "rb").read() for p in paths]

    def forbid_load(self):
        raise AssertionError("并行基线 RGB JPEG 直通不应调用 Image.Image.load()")

    def forbid_save(self, *args, **kwargs):
        raise AssertionError("并行基线 RGB JPEG 直通不应调用 Image.Image.save()")

    out_target = tmp_path / "merged_jpg.pdf" if merge else tmp_path / "single_jpg"
    events = []
    with monkeypatch.context() as mp:
        mp.setattr(Image.Image, "load", forbid_load)
        mp.setattr(Image.Image, "save", forbid_save)
        ImageToPdfConverter().convert(
            paths,
            str(out_target),
            merge=merge,
            max_workers=4,
            on_finished=lambda ok, msg: events.append((ok, msg)),
        )

    assert events and events[0][0] is True
    if merge:
        reader = PdfReader(str(out_target))
        assert len(reader.pages) == 4
        for idx, expected_raw in enumerate(raw_bytes_list):
            assert _extract_first_xobject_bytes(reader.pages[idx]) == expected_raw
    else:
        for idx, expected_raw in enumerate(raw_bytes_list):
            reader = PdfReader(str(out_target / f"photo_{idx}.pdf"))
            assert _extract_first_xobject_bytes(reader.pages[0]) == expected_raw


def test_merge_mode_cancellation_cancels_pending_futures_and_preserves_target(tmp_path, monkeypatch):
    paths = [
        _make_image(tmp_path / f"c_{i:02d}.png", color=(i * 20 % 255, 90, 140))
        for i in range(10)
    ]
    out_pdf = tmp_path / "existing.pdf"
    sentinel = b"%PDF-1.4\n%original-sentinel\n"
    out_pdf.write_bytes(sentinel)

    cancel_event = threading.Event()
    submitted_futures = []
    orig_read = ImageToPdfConverter._read_image_jpeg_payload

    class SpyExecutor(ThreadPoolExecutor):
        def submit(self, fn, *args, **kwargs):
            fut = super().submit(fn, *args, **kwargs)
            submitted_futures.append(fut)
            return fut

    def slow_read(self, path):
        if str(path) == paths[0]:
            cancel_event.set()
        else:
            time.sleep(0.05)
        return orig_read(self, path)

    monkeypatch.setattr(converter_mod, "ThreadPoolExecutor", SpyExecutor)
    monkeypatch.setattr(ImageToPdfConverter, "_read_image_jpeg_payload", slow_read)

    caller_thread_id = threading.get_ident()
    callback_threads = set()
    events = []
    ImageToPdfConverter().convert(
        paths,
        str(out_pdf),
        merge=True,
        max_workers=2,
        should_cancel=cancel_event.is_set,
        on_log=lambda _m: callback_threads.add(threading.get_ident()),
        on_finished=lambda ok, msg: (
            callback_threads.add(threading.get_ident()),
            events.append((ok, msg)),
        ),
    )

    assert len(events) == 1 and events[0][0] is False
    assert "取消" in events[0][1]
    assert callback_threads == {caller_thread_id}
    assert out_pdf.read_bytes() == sentinel, "取消后不得覆盖已有目标 PDF"
    assert len(submitted_futures) < len(paths), "取消后不应继续提交全部剩余图片"


def test_single_mode_cancellation_aborts_cleanly(tmp_path, monkeypatch):
    paths = [
        _make_image(tmp_path / f"s_{i:02d}.png", color=(i * 25 % 255, 110, 130))
        for i in range(8)
    ]
    out_dir = tmp_path / "cancel_single"
    cancel_event = threading.Event()
    orig_read = ImageToPdfConverter._read_image_jpeg_payload

    def cancelling_read(self, path):
        cancel_event.set()
        time.sleep(0.02)
        return orig_read(self, path)

    monkeypatch.setattr(ImageToPdfConverter, "_read_image_jpeg_payload", cancelling_read)

    events = []
    ImageToPdfConverter().convert(
        paths,
        str(out_dir),
        merge=False,
        max_workers=2,
        should_cancel=cancel_event.is_set,
        on_finished=lambda ok, msg: events.append((ok, msg)),
    )

    assert len(events) == 1 and events[0][0] is False
    assert "取消" in events[0][1]


def test_merge_mode_worker_exception_cancels_pending_and_preserves_target(tmp_path, monkeypatch):
    paths = [
        _make_image(tmp_path / f"e_{i:02d}.png", color=(i * 20 % 255, 80, 120))
        for i in range(10)
    ]
    out_pdf = tmp_path / "target.pdf"
    sentinel = b"%PDF-1.4\n%keep-me\n"
    out_pdf.write_bytes(sentinel)

    submitted_futures = []
    orig_read = ImageToPdfConverter._read_image_jpeg_payload

    class SpyExecutor(ThreadPoolExecutor):
        def submit(self, fn, *args, **kwargs):
            fut = super().submit(fn, *args, **kwargs)
            submitted_futures.append(fut)
            return fut

    def failing_read(self, path):
        if str(path) == paths[1]:
            raise RuntimeError("boom on page 2")
        return orig_read(self, path)

    monkeypatch.setattr(converter_mod, "ThreadPoolExecutor", SpyExecutor)
    monkeypatch.setattr(ImageToPdfConverter, "_read_image_jpeg_payload", failing_read)

    events = []
    ImageToPdfConverter().convert(
        paths,
        str(out_pdf),
        merge=True,
        max_workers=2,
        on_finished=lambda ok, msg: events.append((ok, msg)),
    )

    assert len(events) == 1 and events[0][0] is False
    assert "boom on page 2" in events[0][1]
    assert out_pdf.read_bytes() == sentinel, "工作线程异常后不得破坏已有目标 PDF"
    assert len(submitted_futures) < len(paths), "异常后不应继续提交剩余页面"
