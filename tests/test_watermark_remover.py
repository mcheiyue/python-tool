import os
import threading
import time
import pytest
import numpy as np
from PIL import Image
from core.features.image.gemini_watermark_remover import (
    ALPHA_THRESHOLD,
    LOGO_VALUE,
    MAX_ALPHA,
    GeminiWatermarkRemover,
)


def _reference_full_frame_remove(remover: GeminiWatermarkRemover, image: Image.Image) -> np.ndarray:
    """Reference implementation matching the original full-frame RGBA + 3-channel loop."""
    img_rgba = image.convert("RGBA")
    width, height = img_rgba.size
    config = remover.detect_watermark_config(width, height)
    pos = remover.calculate_watermark_position(width, height, config)
    alpha_map = remover.get_alpha_map(config["logoSize"])

    data = np.array(img_rgba)
    x, y, w, h = pos["x"], pos["y"], pos["width"], pos["height"]
    region = data[y:y + h, x:x + w].astype(np.float32)
    mask = alpha_map >= ALPHA_THRESHOLD
    alpha = np.minimum(alpha_map, MAX_ALPHA)
    one_minus_alpha = 1.0 - alpha

    for c in range(3):
        original = (region[:, :, c] - alpha * LOGO_VALUE) / one_minus_alpha
        region[:, :, c] = np.where(mask, np.clip(original, 0, 255), region[:, :, c])

    data[y:y + h, x:x + w] = region.astype(np.uint8)
    return data

class TestGeminiWatermarkRemover:
    @pytest.fixture
    def remover(self):
        return GeminiWatermarkRemover()
        
    def test_detect_watermark_config(self, remover):
        # Small image
        config = remover.detect_watermark_config(500, 500)
        assert config["logoSize"] == 48
        assert config["marginRight"] == 32
        assert config["marginBottom"] == 32
        
        # Large image
        config = remover.detect_watermark_config(2000, 2000)
        assert config["logoSize"] == 96
        assert config["marginRight"] == 64
        assert config["marginBottom"] == 64
        
        # Mixed dimensions (width > 1024, height < 1024) -> small
        config = remover.detect_watermark_config(2000, 500)
        assert config["logoSize"] == 48
        
        # Mixed dimensions (width < 1024, height > 1024) -> small
        config = remover.detect_watermark_config(500, 2000)
        assert config["logoSize"] == 48

    def test_calculate_watermark_position(self, remover):
        config = {
            "logoSize": 48,
            "marginRight": 32,
            "marginBottom": 32
        }
        
        # 1000x1000 image
        pos = remover.calculate_watermark_position(1000, 1000, config)
        
        assert pos["width"] == 48
        assert pos["height"] == 48
        # x = 1000 - 32 - 48 = 920
        assert pos["x"] == 920
        # y = 1000 - 32 - 48 = 920
        assert pos["y"] == 920

    def test_calculate_alpha_map(self, remover):
        # Create a dummy background image (RGB)
        # 2x2 image
        data = np.array([
            [[0, 0, 0], [128, 128, 128]],
            [[255, 255, 255], [0, 255, 0]]
        ], dtype=np.uint8)
        
        bg_image = Image.fromarray(data)
        
        alpha_map = remover.calculate_alpha_map(bg_image)
        
        assert alpha_map.shape == (2, 2)
        assert alpha_map[0, 0] == 0.0          # Black -> 0
        assert np.isclose(alpha_map[0, 1], 128/255.0)  # Grey -> ~0.5
        assert alpha_map[1, 0] == 1.0          # White -> 1.0
        assert alpha_map[1, 1] == 1.0          # Green -> 1.0 (max channel is 255)

    def test_remove_watermark_logic(self, remover):
        # This tests the mathematical logic of removal
        
        # 1. Create original pixel: 100 (grey)
        original_val = 100.0
        
        # 2. Define alpha: 0.5
        alpha = 0.5
        logo_val = 255.0
        
        # 3. Calculate watermarked value
        # watermarked = alpha * logo + (1 - alpha) * original
        # watermarked = 0.5 * 255 + 0.5 * 100 = 127.5 + 50 = 177.5 -> 178
        watermarked_val = 178
        
        # 4. Create dummy data structures
        # 1x1 image region
        image_data = np.array([[[watermarked_val, watermarked_val, watermarked_val]]], dtype=np.uint8)
        
        # 1x1 alpha map
        alpha_map = np.array([[alpha]], dtype=np.float32)
        
        position = {"x": 0, "y": 0, "width": 1, "height": 1}
        
        # 5. Run removal
        result = remover.remove_watermark(image_data, alpha_map, position)
        
        # 6. Check if original value is restored
        # recovered = (178 - 0.5 * 255) / 0.5 = (178 - 127.5) / 0.5 = 50.5 / 0.5 = 101
        # Due to integer rounding during watermarking, we expect small error
        recovered_val = result[0, 0, 0]
        
        assert 99 <= recovered_val <= 102

    def test_remove_watermark_vectorized_preserves_rgba_alpha(self, remover):
        rng = np.random.default_rng(42)
        rgba = rng.integers(0, 256, size=(60, 60, 4), dtype=np.uint8)
        alpha_map = rng.uniform(0.0, 1.0, size=(20, 20)).astype(np.float32)
        position = {"x": 10, "y": 15, "width": 20, "height": 20}

        expected = rgba.copy()
        region = expected[15:35, 10:30].astype(np.float32)
        mask = alpha_map >= ALPHA_THRESHOLD
        alpha = np.minimum(alpha_map, MAX_ALPHA)
        one_minus_alpha = 1.0 - alpha
        for c in range(3):
            orig = (region[:, :, c] - alpha * LOGO_VALUE) / one_minus_alpha
            region[:, :, c] = np.where(mask, np.clip(orig, 0, 255), region[:, :, c])
        expected[15:35, 10:30] = region.astype(np.uint8)

        actual = remover.remove_watermark(rgba.copy(), alpha_map, position)
        np.testing.assert_array_equal(actual, expected)
        np.testing.assert_array_equal(actual[:, :, 3], rgba[:, :, 3])

    def test_process_image_data_rgb_equivalence_and_immutability(self, remover):
        rng = np.random.default_rng(1)
        src_arr = rng.integers(40, 220, size=(200, 240, 3), dtype=np.uint8)
        src_img = Image.fromarray(src_arr)
        before_snapshot = np.array(src_img)

        out_img = remover.process_image_data(src_img)

        assert out_img is not src_img
        assert out_img.mode == "RGB"
        assert out_img.size == src_img.size
        # Caller's original image must not be mutated
        np.testing.assert_array_equal(np.array(src_img), before_snapshot)
        # Pixel-for-pixel identical to full-frame reference
        expected_rgb = _reference_full_frame_remove(remover, src_img)[:, :, :3]
        np.testing.assert_array_equal(np.array(out_img), expected_rgb)

    def test_process_image_data_rgba_equivalence_and_alpha_preserved(self, remover):
        rng = np.random.default_rng(2)
        src_arr = rng.integers(0, 256, size=(200, 240, 4), dtype=np.uint8)
        src_img = Image.fromarray(src_arr)
        before_snapshot = np.array(src_img)

        out_img = remover.process_image_data(src_img)

        assert out_img is not src_img
        assert out_img.mode == "RGBA"
        assert out_img.size == src_img.size
        np.testing.assert_array_equal(np.array(src_img), before_snapshot)

        expected_rgba = _reference_full_frame_remove(remover, src_img)
        np.testing.assert_array_equal(np.array(out_img), expected_rgba)
        np.testing.assert_array_equal(np.array(out_img)[:, :, 3], src_arr[:, :, 3])

    @pytest.mark.parametrize(
        "mode,ext,expected_data_mode,has_transparency",
        [
            ("RGB", ".png", "RGB", False),
            ("RGBA", ".png", "RGBA", True),
            ("P", ".png", "RGB", False),
            ("P", ".png", "RGBA", True),
            ("L", ".png", "RGB", False),
            ("LA", ".png", "RGBA", True),
            ("CMYK", ".tiff", "RGB", False),
        ],
    )
    def test_process_image_modes_roundtrip(
        self, remover, tmp_path, mode, ext, expected_data_mode, has_transparency
    ):
        src_path = tmp_path / f"sample_{mode}_{int(has_transparency)}{ext}"
        out_path = tmp_path / f"clean_{mode}_{int(has_transparency)}{ext}"

        if mode == "P":
            base = Image.new("RGB", (180, 160), (140, 150, 160)).convert("P")
            save_kwargs = {"transparency": 0} if has_transparency else {}
            base.save(src_path, **save_kwargs)
        elif mode == "RGBA":
            Image.new("RGBA", (180, 160), (140, 150, 160, 128)).save(src_path)
        elif mode == "LA":
            Image.new("LA", (180, 160), (140, 128)).save(src_path)
        elif mode == "CMYK":
            Image.new("CMYK", (180, 160), (10, 20, 30, 40)).save(src_path)
        else:
            Image.new(mode, (180, 160), 140 if mode == "L" else (140, 150, 160)).save(src_path)

        with Image.open(src_path) as opened:
            processed = remover.process_image_data(opened)
            assert processed is not opened
            assert processed.mode == expected_data_mode
            assert processed.size == (180, 160)

        assert remover.process_image(str(src_path), str(out_path)) is True
        assert out_path.is_file()
        with Image.open(out_path) as saved:
            assert saved.mode == mode
            assert saved.size == (180, 160)

    @pytest.mark.parametrize("size", [(20, 20), (32, 32), (60, 60), (100, 50), (50, 100)])
    def test_small_images_do_not_wrap_or_fail(self, remover, size):
        src_img = Image.new("RGB", size, (180, 180, 180))
        before = np.array(src_img)

        out_img = remover.process_image_data(src_img)

        assert out_img is not src_img
        assert out_img.mode == "RGB"
        assert out_img.size == size
        np.testing.assert_array_equal(np.array(src_img), before)
        if size[0] <= 32 or size[1] <= 32:
            # Watermark box lies completely outside image bounds -> pixels unchanged
            np.testing.assert_array_equal(np.array(out_img), before)

    def test_4k_rgb_patch_crop_is_faster_than_full_frame(self, remover):
        # Warm up 96x96 alpha map cache
        remover.get_alpha_map(96)
        img_4k = Image.new("RGB", (3840, 2160), (120, 140, 160))

        # Measure full-frame RGBA conversion + NumPy + split()[3] baseline
        t0 = time.perf_counter()
        full_rgba = Image.fromarray(_reference_full_frame_remove(remover, img_4k))
        bg = Image.new("RGB", full_rgba.size, (255, 255, 255))
        bg.paste(full_rgba, mask=full_rgba.split()[3])
        full_frame_elapsed = time.perf_counter() - t0

        # Measure optimized patch-cropped path (average of 3 runs)
        t1 = time.perf_counter()
        for _ in range(3):
            out = remover.process_image_data(img_4k)
        patch_elapsed = (time.perf_counter() - t1) / 3.0

        assert out.mode == "RGB"
        assert out.size == (3840, 2160)
        assert patch_elapsed < full_frame_elapsed / 3.0, (
            f"Expected patch crop ({patch_elapsed*1000:.2f}ms) to be >3x faster "
            f"than full-frame ({full_frame_elapsed*1000:.2f}ms)"
        )

    def test_get_alpha_map_thread_safe_single_load(self, monkeypatch):
        remover = GeminiWatermarkRemover()
        orig_load = remover._load_bg_image
        load_count = 0
        count_lock = threading.Lock()
        barrier = threading.Barrier(8)

        def slow_load(size: int):
            nonlocal load_count
            time.sleep(0.02)
            with count_lock:
                load_count += 1
            return orig_load(size)

        monkeypatch.setattr(remover, "_load_bg_image", slow_load)

        results = []
        errors = []

        def worker():
            try:
                barrier.wait(timeout=5)
                results.append(remover.get_alpha_map(48))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        assert not errors
        assert load_count == 1
        assert len(results) == 8
        assert all(arr is results[0] for arr in results)

    def test_process_batch_empty_returns_empty_without_executor(self, remover, monkeypatch):
        import core.features.image.gemini_watermark_remover as mod

        def fail_executor(*args, **kwargs):
            raise AssertionError("ThreadPoolExecutor should not be created for empty input")

        monkeypatch.setattr(mod, "ThreadPoolExecutor", fail_executor)
        assert remover.process_batch([]) == []

    def test_process_batch_preserves_input_order_under_parallel_execution(
        self, remover, tmp_path, monkeypatch
    ):
        names = ["first.png", "second.png", "third.png", "fourth.png"]
        files = []
        for idx, name in enumerate(names):
            p = tmp_path / name
            Image.new("RGB", (200, 200), (40 + idx * 20, 80, 120)).save(p)
            files.append(str(p))

        out_dir = tmp_path / "out"
        delays = {
            "first.png": 0.09,
            "second.png": 0.06,
            "third.png": 0.03,
            "fourth.png": 0.0,
        }
        orig_process_image = remover.process_image

        def delayed_process_image(input_path, output_path=None, **kwargs):
            time.sleep(delays[os.path.basename(input_path)])
            return orig_process_image(input_path, output_path, **kwargs)

        monkeypatch.setattr(remover, "process_image", delayed_process_image)

        main_thread = threading.current_thread()
        progress_events = []
        progress_threads = []

        def on_progress(completed, total, basename):
            progress_events.append((completed, total, basename))
            progress_threads.append(threading.current_thread())

        outputs = remover.process_batch(
            files,
            output_dir=str(out_dir),
            on_progress=on_progress,
            max_workers=4,
        )

        expected = [
            str(out_dir / f"{os.path.splitext(name)[0]}_clean.png")
            for name in names
        ]
        assert outputs == expected
        assert all(os.path.isfile(p) for p in outputs)
        assert [e[0] for e in progress_events] == [1, 2, 3, 4]
        assert all(e[1] == 4 for e in progress_events)
        assert all(t is main_thread for t in progress_threads)

    def test_process_batch_isolates_partial_failures(self, remover, tmp_path):
        valid1 = tmp_path / "v1.png"
        valid2 = tmp_path / "v2.png"
        corrupt = tmp_path / "corrupt.png"
        missing = tmp_path / "missing.png"

        Image.new("RGB", (160, 160), (50, 90, 130)).save(valid1)
        Image.new("RGB", (160, 160), (70, 110, 150)).save(valid2)
        corrupt.write_bytes(b"not a valid png")

        out_dir = tmp_path / "out"
        logs = []
        outputs = remover.process_batch(
            [str(valid1), str(missing), str(valid2), str(corrupt)],
            output_dir=str(out_dir),
            on_log=logs.append,
            max_workers=2,
        )

        assert outputs == [
            str(out_dir / "v1_clean.png"),
            str(out_dir / "v2_clean.png"),
        ]
        assert all(os.path.isfile(p) for p in outputs)
        assert any("Failed" in line and "missing.png" in line for line in logs)
        assert any("Failed" in line and "corrupt.png" in line for line in logs)

    def test_process_batch_serial_fallback_for_single_file_and_max_workers_one(
        self, remover, tmp_path, monkeypatch
    ):
        import core.features.image.gemini_watermark_remover as mod

        def fail_executor(*args, **kwargs):
            raise AssertionError("ThreadPoolExecutor should not be created in serial mode")

        monkeypatch.setattr(mod, "ThreadPoolExecutor", fail_executor)

        img1 = tmp_path / "a.png"
        img2 = tmp_path / "b.png"
        Image.new("RGB", (120, 120), (30, 60, 90)).save(img1)
        Image.new("RGB", (120, 120), (60, 90, 120)).save(img2)

        single_out = tmp_path / "single"
        res_single = remover.process_batch([str(img1)], output_dir=str(single_out))
        assert res_single == [str(single_out / "a_clean.png")]

        serial_out = tmp_path / "serial"
        res_serial = remover.process_batch(
            [str(img1), str(img2)],
            output_dir=str(serial_out),
            max_workers=1,
        )
        assert res_serial == [
            str(serial_out / "a_clean.png"),
            str(serial_out / "b_clean.png"),
        ]

    def test_process_batch_should_cancel_before_start_and_mid_batch(
        self, remover, tmp_path, monkeypatch
    ):
        files = []
        for idx in range(6):
            p = tmp_path / f"img_{idx}.png"
            Image.new("RGB", (120, 120), (20 * idx, 40, 80)).save(p)
            files.append(str(p))

        # 1. Cancel before start
        out_pre = tmp_path / "pre"
        assert remover.process_batch(
            files,
            output_dir=str(out_pre),
            max_workers=2,
            should_cancel=lambda: True,
        ) == []

        # 2. Cancel mid-batch after first completion
        out_mid = tmp_path / "mid"
        cancel_event = threading.Event()
        orig_process_image = remover.process_image
        processed_count = 0
        count_lock = threading.Lock()

        def slow_process_image(input_path, output_path=None, **kwargs):
            nonlocal processed_count
            time.sleep(0.05)
            ok = orig_process_image(input_path, output_path, **kwargs)
            with count_lock:
                processed_count += 1
            return ok

        monkeypatch.setattr(remover, "process_image", slow_process_image)

        def on_progress(completed, total, basename):
            if completed >= 1:
                cancel_event.set()

        results = remover.process_batch(
            files,
            output_dir=str(out_mid),
            on_progress=on_progress,
            max_workers=2,
            should_cancel=cancel_event.is_set,
        )

        assert cancel_event.is_set()
        assert 1 <= len(results) < len(files)
        assert processed_count < len(files)
        assert all(os.path.isfile(p) for p in results)

    def test_process_batch_serializes_on_log_callbacks(self, remover, tmp_path):
        files = []
        for idx in range(4):
            p = tmp_path / f"log_{idx}.png"
            Image.new("RGB", (120, 120), (50, 60, 70)).save(p)
            files.append(str(p))

        active = 0
        overlap_detected = False

        def on_log(_msg):
            nonlocal active, overlap_detected
            if active > 0:
                overlap_detected = True
            active += 1
            time.sleep(0.005)
            active -= 1

        out_dir = tmp_path / "out"
        outputs = remover.process_batch(
            files,
            output_dir=str(out_dir),
            on_log=on_log,
            max_workers=4,
        )
        assert len(outputs) == 4
        assert not overlap_detected

    def test_process_batch_serializes_same_name_files_in_different_dirs_with_output_dir(
        self, remover, tmp_path, monkeypatch
    ):
        dir_a = tmp_path / "dir_a"
        dir_b = tmp_path / "dir_b"
        dir_c = tmp_path / "dir_c"
        for d in (dir_a, dir_b, dir_c):
            d.mkdir()

        img_a = dir_a / "dup.png"
        img_other = dir_a / "other.png"
        img_b = dir_b / "dup.png"
        img_c = dir_c / "dup.png"
        Image.new("RGB", (120, 120), (220, 40, 40)).save(img_a)
        Image.new("RGB", (120, 120), (220, 220, 40)).save(img_other)
        Image.new("RGB", (120, 120), (40, 220, 40)).save(img_b)
        Image.new("RGB", (120, 120), (40, 40, 220)).save(img_c)

        out_dir = tmp_path / "out"
        orig_process_image = remover.process_image
        state_lock = threading.Lock()
        active_by_target: dict[str, int] = {}
        overlap_detected = False
        dup_exec_order: list[str] = []

        delays = {
            str(img_a): 0.06,
            str(img_b): 0.02,
            str(img_c): 0.0,
            str(img_other): 0.01,
        }

        def tracked_process_image(input_path, output_path=None, **kwargs):
            nonlocal overlap_detected
            resolved = output_path or remover.default_output_path(input_path)
            key = os.path.normcase(os.path.normpath(resolved))
            with state_lock:
                if active_by_target.get(key, 0) > 0:
                    overlap_detected = True
                active_by_target[key] = active_by_target.get(key, 0) + 1
                if os.path.basename(input_path) == "dup.png":
                    dup_exec_order.append(input_path)
            try:
                time.sleep(delays[input_path])
                return orig_process_image(input_path, output_path, **kwargs)
            finally:
                with state_lock:
                    active_by_target[key] -= 1

        monkeypatch.setattr(remover, "process_image", tracked_process_image)

        main_thread = threading.current_thread()
        progress_events = []
        progress_threads = []

        def on_progress(completed, total, basename):
            progress_events.append((completed, total, basename))
            progress_threads.append(threading.current_thread())

        inputs = [str(img_a), str(img_other), str(img_b), str(img_c)]
        outputs = remover.process_batch(
            inputs,
            output_dir=str(out_dir),
            on_progress=on_progress,
            max_workers=4,
        )

        dup_out = str(out_dir / "dup_clean.png")
        other_out = str(out_dir / "other_clean.png")
        assert not overlap_detected
        assert dup_exec_order == [str(img_a), str(img_b), str(img_c)]
        assert outputs == [dup_out, other_out, dup_out, dup_out]
        assert [e[0] for e in progress_events] == [1, 2, 3, 4]
        assert all(t is main_thread for t in progress_threads)

        # Last writer (img_c, blue) deterministically wins
        with Image.open(dup_out) as saved:
            assert saved.getpixel((10, 10)) == (40, 40, 220)

    def test_process_batch_serializes_same_dir_a_png_and_a_jpg_sharing_target(
        self, remover, tmp_path, monkeypatch
    ):
        img_png = tmp_path / "a.png"
        img_other = tmp_path / "other.png"
        img_jpg = tmp_path / "a.jpg"
        Image.new("RGB", (120, 120), (220, 40, 40)).save(img_png)
        Image.new("RGB", (120, 120), (40, 220, 40)).save(img_other)
        Image.new("RGB", (120, 120), (40, 40, 220)).save(img_jpg, format="JPEG", quality=95)

        # Force both a.png and a.jpg to resolve to the same default output path a_clean.png
        def png_default_output(input_path: str) -> str:
            dir_name = os.path.dirname(input_path)
            stem, _ = os.path.splitext(os.path.basename(input_path))
            return os.path.join(dir_name, f"{stem}_clean.png")

        monkeypatch.setattr(remover, "default_output_path", png_default_output)

        orig_process_image = remover.process_image
        state_lock = threading.Lock()
        active_by_target: dict[str, int] = {}
        overlap_detected = False
        a_exec_order: list[str] = []

        def tracked_process_image(input_path, output_path=None, **kwargs):
            nonlocal overlap_detected
            resolved = output_path or remover.default_output_path(input_path)
            key = os.path.normcase(os.path.normpath(resolved))
            with state_lock:
                if active_by_target.get(key, 0) > 0:
                    overlap_detected = True
                active_by_target[key] = active_by_target.get(key, 0) + 1
                if os.path.splitext(os.path.basename(input_path))[0] == "a":
                    a_exec_order.append(input_path)
            try:
                if input_path == str(img_png):
                    time.sleep(0.06)
                return orig_process_image(input_path, output_path, **kwargs)
            finally:
                with state_lock:
                    active_by_target[key] -= 1

        monkeypatch.setattr(remover, "process_image", tracked_process_image)

        outputs = remover.process_batch(
            [str(img_png), str(img_other), str(img_jpg)],
            output_dir=None,
            max_workers=4,
        )

        a_out = str(tmp_path / "a_clean.png")
        other_out = str(tmp_path / "other_clean.png")
        assert not overlap_detected
        assert a_exec_order == [str(img_png), str(img_jpg)]
        assert outputs == [a_out, other_out, a_out]

        # Last writer (a.jpg, blue) deterministically wins (JPEG compression tolerance)
        with Image.open(a_out) as saved:
            r, g, b = saved.getpixel((10, 10))
            assert b > 200 and r < 60 and g < 60

    def test_process_batch_serializes_duplicate_input_paths(
        self, remover, tmp_path, monkeypatch
    ):
        img_dup = tmp_path / "same.png"
        img_other = tmp_path / "other.png"
        Image.new("RGB", (120, 120), (100, 120, 140)).save(img_dup)
        Image.new("RGB", (120, 120), (40, 200, 80)).save(img_other)

        orig_process_image = remover.process_image
        state_lock = threading.Lock()
        active_by_target: dict[str, int] = {}
        overlap_detected = False
        dup_call_count = 0
        dup_call_sequence: list[int] = []

        def tracked_process_image(input_path, output_path=None, **kwargs):
            nonlocal overlap_detected, dup_call_count
            resolved = output_path or remover.default_output_path(input_path)
            key = os.path.normcase(os.path.normpath(resolved))
            with state_lock:
                if active_by_target.get(key, 0) > 0:
                    overlap_detected = True
                active_by_target[key] = active_by_target.get(key, 0) + 1
                call_id = None
                if input_path == str(img_dup):
                    dup_call_count += 1
                    call_id = dup_call_count
                    dup_call_sequence.append(call_id)
            try:
                if call_id == 1:
                    time.sleep(0.06)
                ok = orig_process_image(input_path, output_path, **kwargs)
                if ok and call_id is not None:
                    # Stamp distinct color per call to confirm last-writer-wins
                    color = (200, 30, 30) if call_id == 1 else (30, 30, 210)
                    Image.new("RGB", (120, 120), color).save(resolved)
                return ok
            finally:
                with state_lock:
                    active_by_target[key] -= 1

        monkeypatch.setattr(remover, "process_image", tracked_process_image)

        outputs = remover.process_batch(
            [str(img_dup), str(img_other), str(img_dup)],
            output_dir=None,
            max_workers=4,
        )

        dup_out = str(tmp_path / "same_clean.png")
        other_out = str(tmp_path / "other_clean.png")
        assert not overlap_detected
        assert dup_call_sequence == [1, 2]
        assert outputs == [dup_out, other_out, dup_out]
        with Image.open(dup_out) as saved:
            assert saved.getpixel((10, 10)) == (30, 30, 210)

    def test_process_batch_single_target_group_falls_back_to_serial_without_executor(
        self, remover, tmp_path, monkeypatch
    ):
        import core.features.image.gemini_watermark_remover as mod

        def fail_executor(*args, **kwargs):
            raise AssertionError("ThreadPoolExecutor should not be created when num_groups <= 1")

        monkeypatch.setattr(mod, "ThreadPoolExecutor", fail_executor)

        img = tmp_path / "only.png"
        Image.new("RGB", (120, 120), (80, 90, 100)).save(img)

        outputs = remover.process_batch([str(img), str(img)], max_workers=4)
        expected = str(tmp_path / "only_clean.png")
        assert outputs == [expected, expected]

    def test_process_batch_group_isolates_failure_and_checks_cancel_between_items(
        self, remover, tmp_path, monkeypatch
    ):
        dir_a = tmp_path / "a"
        dir_b = tmp_path / "b"
        dir_c = tmp_path / "c"
        for d in (dir_a, dir_b, dir_c):
            d.mkdir()

        bad = dir_a / "dup.png"
        bad.write_bytes(b"corrupt")
        good1 = dir_b / "dup.png"
        good2 = dir_c / "dup.png"
        other = dir_a / "other.png"
        Image.new("RGB", (120, 120), (40, 200, 40)).save(good1)
        Image.new("RGB", (120, 120), (40, 40, 200)).save(good2)
        Image.new("RGB", (120, 120), (200, 200, 40)).save(other)

        # 1. Failure of first item in a group must not stop subsequent items in same group
        out_fail = tmp_path / "out_fail"
        outputs = remover.process_batch(
            [str(bad), str(other), str(good1)],
            output_dir=str(out_fail),
            max_workers=4,
        )
        assert outputs == [
            str(out_fail / "other_clean.png"),
            str(out_fail / "dup_clean.png"),
        ]
        with Image.open(out_fail / "dup_clean.png") as saved:
            assert saved.getpixel((10, 10)) == (40, 200, 40)

        # 2. Cancellation triggered inside a group skips remaining items in that group
        out_cancel = tmp_path / "out_cancel"
        cancel_event = threading.Event()
        orig_process_image = remover.process_image
        processed_paths: list[str] = []
        paths_lock = threading.Lock()

        def cancel_after_good1(input_path, output_path=None, **kwargs):
            ok = orig_process_image(input_path, output_path, **kwargs)
            with paths_lock:
                processed_paths.append(input_path)
            if input_path == str(good1):
                cancel_event.set()
            return ok

        monkeypatch.setattr(remover, "process_image", cancel_after_good1)

        remover.process_batch(
            [str(good1), str(other), str(good2)],
            output_dir=str(out_cancel),
            max_workers=4,
            should_cancel=cancel_event.is_set,
        )
        assert str(good1) in processed_paths
        assert str(good2) not in processed_paths