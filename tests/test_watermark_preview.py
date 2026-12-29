from pathlib import Path
from threading import Event

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtGui import QImage, QPixmap

from core import task_registry
from core.features.image.gemini_watermark_remover import (
    ALPHA_THRESHOLD,
    LOGO_VALUE,
    MAX_ALPHA,
    GeminiWatermarkRemover,
)
from ui.interfaces.image import watermark_remove_interface as wri
from ui.interfaces.image.watermark_remove_interface import (
    PREVIEW_MAX_SIZE,
    WatermarkRemoveInterface,
)


def _create_watermarked_image(path: Path, size: tuple[int, int], base_rgb=(100, 120, 140)) -> np.ndarray:
    """Create an RGB PNG with a synthetic Gemini watermark blended into the bottom-right corner."""
    remover = GeminiWatermarkRemover()
    width, height = size
    clean = np.full((height, width, 3), base_rgb, dtype=np.uint8)
    watermarked = clean.copy()

    config = remover.detect_watermark_config(width, height)
    pos = remover.calculate_watermark_position(width, height, config)
    alpha_map = remover.get_alpha_map(config["logoSize"])

    x, y, w, h = pos["x"], pos["y"], pos["width"], pos["height"]
    alpha = np.minimum(alpha_map, MAX_ALPHA)[:, :, np.newaxis]
    mask = (alpha_map >= ALPHA_THRESHOLD)[:, :, np.newaxis]
    region = watermarked[y:y + h, x:x + w].astype(np.float32)
    blended = alpha * LOGO_VALUE + (1.0 - alpha) * region
    watermarked[y:y + h, x:x + w] = np.where(mask, np.clip(np.round(blended), 0, 255), region).astype(np.uint8)

    Image.fromarray(watermarked, mode="RGB").save(path)
    return clean


@pytest.fixture
def isolated_page(qtbot, monkeypatch):
    registry = task_registry.TaskRegistry()
    monkeypatch.setattr(task_registry, "registry", registry)
    page = WatermarkRemoveInterface()
    qtbot.addWidget(page)
    yield page, registry
    page.preview_pool.waitForDone(5000)
    page.pool.waitForDone(5000)
    qtbot.waitUntil(lambda: not registry.has_active(), timeout=5000)
    registry.deleteLater()


def test_preview_decodes_source_image_once_per_update(isolated_page, qtbot, monkeypatch, tmp_path):
    page, _ = isolated_page
    img_path = tmp_path / "sample.png"
    Image.new("RGB", (600, 400), (40, 80, 120)).save(img_path)

    # Warm alpha map cache so Image.open counts only source image decodes.
    page.remover.get_alpha_map(48)

    opened_paths = []
    real_open = wri.Image.open

    def counting_open(fp, *args, **kwargs):
        opened_paths.append(Path(fp))
        return real_open(fp, *args, **kwargs)

    monkeypatch.setattr(wri.Image, "open", counting_open)

    original_set_args = []
    real_set_image = page.original_image.setImage

    def spy_set_image(img=None):
        original_set_args.append(img)
        return real_set_image(img)

    monkeypatch.setattr(page.original_image, "setImage", spy_set_image)

    page.update_preview(str(img_path))
    qtbot.waitUntil(lambda: len(original_set_args) == 1, timeout=5000)

    assert opened_paths == [img_path]
    assert isinstance(original_set_args[0], QPixmap)
    assert not page.original_image.isNull()
    assert not page.processed_image.isNull()


def test_large_image_runs_full_resolution_watermark_removal(isolated_page, qtbot, monkeypatch, tmp_path):
    page, _ = isolated_page
    img_path = tmp_path / "large_1200.png"
    clean_arr = _create_watermarked_image(img_path, (1200, 1200), base_rgb=(90, 110, 130))

    seen_sizes = []
    processed_outputs = []
    real_process = page.remover.process_image_data

    def spy_process(img):
        seen_sizes.append(img.size)
        out = real_process(img)
        processed_outputs.append(out.copy())
        return out

    monkeypatch.setattr(page.remover, "process_image_data", spy_process)

    page.update_preview(str(img_path))
    qtbot.waitUntil(lambda: not page.processed_image.isNull(), timeout=5000)

    assert seen_sizes == [(1200, 1200)]
    assert len(processed_outputs) == 1
    out_arr = np.array(processed_outputs[0])
    # 1200x1200 uses 96x96 watermark at bottom-right (margin 64); verify restoration accuracy.
    pos = page.remover.calculate_watermark_position(
        1200, 1200, page.remover.detect_watermark_config(1200, 1200)
    )
    x, y, w, h = pos["x"], pos["y"], pos["width"], pos["height"]
    max_diff = np.max(np.abs(out_arr[y:y + h, x:x + w].astype(int) - clean_arr[y:y + h, x:x + w].astype(int)))
    assert max_diff <= 2


@pytest.mark.parametrize(
    "orig_size,expected_thumb,expected_widget",
    [
        ((1600, 1200), (300, 225), (300, 225)),
        ((1200, 1600), (225, 300), (225, 300)),
        ((100, 50), (100, 50), (300, 150)),
        ((50, 100), (50, 100), (150, 300)),
    ],
)
def test_thumbnail_rgba_buffer_bounds_and_aspect_scaling(
    isolated_page, qtbot, tmp_path, orig_size, expected_thumb, expected_widget
):
    page, _ = isolated_page
    img_path = tmp_path / f"img_{orig_size[0]}x{orig_size[1]}.png"
    Image.new("RGB", orig_size, (70, 130, 190)).save(img_path)

    orig_qim, proc_qim, orig_w, orig_h = page._build_preview(str(img_path))
    assert (orig_w, orig_h) == orig_size
    assert (orig_qim.width(), orig_qim.height()) == expected_thumb
    assert (proc_qim.width(), proc_qim.height()) == expected_thumb
    assert orig_qim.width() <= PREVIEW_MAX_SIZE and orig_qim.height() <= PREVIEW_MAX_SIZE
    assert proc_qim.width() <= PREVIEW_MAX_SIZE and proc_qim.height() <= PREVIEW_MAX_SIZE
    max_bytes = PREVIEW_MAX_SIZE * PREVIEW_MAX_SIZE * 4
    assert orig_qim.sizeInBytes() <= max_bytes
    assert proc_qim.sizeInBytes() <= max_bytes
    assert orig_qim.format() == QImage.Format.Format_RGBA8888
    assert proc_qim.format() == QImage.Format.Format_RGBA8888

    page.update_preview(str(img_path))
    qtbot.waitUntil(lambda: not page.processed_image.isNull(), timeout=5000)

    assert (page.original_image.width(), page.original_image.height()) == expected_widget
    assert (page.processed_image.width(), page.processed_image.height()) == expected_widget


def test_rapid_clicks_drop_stale_preview_result(isolated_page, qtbot, monkeypatch, tmp_path):
    page, _ = isolated_page
    first_path = tmp_path / "first_red.png"
    second_path = tmp_path / "second_blue.png"
    Image.new("RGB", (400, 400), (220, 20, 20)).save(first_path)
    Image.new("RGB", (400, 400), (20, 20, 220)).save(second_path)

    first_started = Event()
    release_first = Event()
    real_build = page._build_preview

    def controlled_build(path):
        if Path(path) == first_path:
            first_started.set()
            release_first.wait(5)
        return real_build(path)

    monkeypatch.setattr(page, "_build_preview", controlled_build)

    try:
        page.update_preview(str(first_path))
        assert first_started.wait(5)
        # User rapidly selects second item while first preview is still running.
        page.update_preview(str(second_path))
        release_first.set()

        qtbot.waitUntil(
            lambda: not page.original_image.isNull()
            and page.original_image.image.pixelColor(10, 10).blue() > 200,
            timeout=5000,
        )
        # Ensure first preview did not overwrite the second preview.
        color = page.original_image.image.pixelColor(10, 10)
        assert color.red() < 50 and color.blue() > 200
    finally:
        release_first.set()


def test_clear_files_invalidates_inflight_preview(isolated_page, qtbot, monkeypatch, tmp_path):
    page, _ = isolated_page
    img_path = tmp_path / "slow.png"
    Image.new("RGB", (400, 400), (20, 200, 20)).save(img_path)

    started = Event()
    release = Event()
    real_build = page._build_preview

    def slow_build(path):
        started.set()
        release.wait(5)
        return real_build(path)

    monkeypatch.setattr(page, "_build_preview", slow_build)

    try:
        page.on_files_dropped([str(img_path)])
        assert started.wait(5)
        req_before_clear = page._preview_request_id

        page.clear_files()
        assert page._preview_request_id > req_before_clear

        release.set()
        assert page.preview_pool.waitForDone(5000)
        qtbot.wait(50)

        assert page.original_image.isNull()
        assert page.processed_image.isNull()
        assert page.log_text.toPlainText() == ""
    finally:
        release.set()


def test_preview_does_not_interfere_with_batch_start_processing(isolated_page, qtbot, monkeypatch, tmp_path):
    page, _ = isolated_page
    img_path = tmp_path / "batch_item.png"
    Image.new("RGB", (400, 300), (120, 140, 160)).save(img_path)

    preview_started = Event()
    release_preview = Event()
    real_build = page._build_preview

    def blocked_build(path):
        preview_started.set()
        release_preview.wait(5)
        return real_build(path)

    monkeypatch.setattr(page, "_build_preview", blocked_build)

    try:
        page.on_files_dropped([str(img_path)])
        assert preview_started.wait(5)

        # Preview pool is busy, but batch pool must remain idle so start_btn is enabled.
        assert page.pool.waitForDone(0)
        assert page.start_btn.isEnabled()

        # Start batch processing while preview worker is still blocked.
        page.start_processing()
        qtbot.waitUntil(lambda: page.start_btn.isEnabled(), timeout=5000)

        expected_output = Path(page.remover.default_output_path(str(img_path)))
        assert expected_output.is_file()
        assert "所有任务已完成！" in page.log_text.toPlainText()
    finally:
        release_preview.set()


@pytest.mark.parametrize("mode", ["P", "L", "LA", "RGBA"])
def test_preview_handles_palette_grayscale_and_alpha_modes(isolated_page, qtbot, tmp_path, mode):
    page, _ = isolated_page
    img_path = tmp_path / f"mode_{mode}.png"
    if mode == "P":
        Image.new("RGB", (420, 360), (80, 140, 200)).convert("P").save(img_path, transparency=0)
    elif mode == "L":
        Image.new("L", (420, 360), 150).save(img_path)
    elif mode == "LA":
        Image.new("LA", (420, 360), (150, 200)).save(img_path)
    else:
        Image.new("RGBA", (420, 360), (80, 140, 200, 180)).save(img_path)

    page.update_preview(str(img_path))
    qtbot.waitUntil(lambda: not page.processed_image.isNull(), timeout=5000)

    assert not page.original_image.isNull()
    assert page.original_image.width() == PREVIEW_MAX_SIZE
    assert page.processed_image.width() == PREVIEW_MAX_SIZE
    assert page.log_text.toPlainText() == ""


def test_preview_missing_and_unreadable_files_log_cleanly(isolated_page, qtbot, tmp_path):
    page, _ = isolated_page

    missing_path = tmp_path / "does_not_exist.png"
    page.update_preview(str(missing_path))
    qtbot.waitUntil(lambda: "预览失败:" in page.log_text.toPlainText(), timeout=5000)

    page.log_text.clear()
    corrupt_path = tmp_path / "corrupt.png"
    corrupt_path.write_bytes(b"not a valid image payload")
    page.update_preview(str(corrupt_path))
    qtbot.waitUntil(lambda: "预览失败:" in page.log_text.toPlainText(), timeout=5000)


def test_task_registry_shutdown_cancels_pending_preview(isolated_page, qtbot, monkeypatch, tmp_path):
    page, registry = isolated_page
    first_path = tmp_path / "first.png"
    second_path = tmp_path / "second.png"
    Image.new("RGB", (400, 400), (100, 100, 100)).save(first_path)
    Image.new("RGB", (400, 400), (150, 150, 150)).save(second_path)

    first_started = Event()
    release_first = Event()
    built_paths = []
    real_build = page._build_preview

    def controlled_build(path):
        built_paths.append(Path(path))
        if Path(path) == first_path:
            first_started.set()
            release_first.wait(5)
        return real_build(path)

    monkeypatch.setattr(page, "_build_preview", controlled_build)

    try:
        page.update_preview(str(first_path))
        assert first_started.wait(5)
        page.update_preview(str(second_path))

        registry.begin_shutdown()
        release_first.set()
        assert page.preview_pool.waitForDone(5000)
        qtbot.waitUntil(lambda: not registry.has_active(), timeout=5000)

        # Queued second preview was cancelled by task_registry before executing.
        assert built_paths == [first_path]
    finally:
        release_first.set()

