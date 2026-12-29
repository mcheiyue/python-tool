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