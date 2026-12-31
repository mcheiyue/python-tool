"""剪贴板图片处理功能测试"""
import gc
from pathlib import Path
import threading
import time
import pytest
from unittest.mock import Mock, patch, MagicMock
from PIL import Image
from PyQt6.QtCore import QEvent, QThread
from PyQt6.QtGui import QImage, QColor
from PyQt6.QtWidgets import QApplication

from core.features.image.clipboard_handler import ClipboardImageHandler
from ui.interfaces.utils.clipboard_interface import ClipboardInterface
from ui.threads import is_busy


class TestClipboardImageHandler:
    """测试剪贴板图片处理器"""
    
    @pytest.fixture
    def handler(self, qapp):
        """创建处理器实例"""
        return ClipboardImageHandler()
    
    @pytest.fixture
    def sample_image(self):
        """创建测试图片"""
        img = Image.new('RGB', (100, 100), color='red')
        return img
    
    @pytest.fixture
    def sample_qimage(self):
        """创建测试 QImage"""
        qimage = QImage(100, 100, QImage.Format.Format_RGB32)
        qimage.fill(0xFF0000)  # 红色
        return qimage
    
    def test_get_image_with_image(self, handler, sample_qimage):
        """测试从剪贴板获取图片 - 有图片时"""
        with patch('PyQt6.QtWidgets.QApplication.clipboard') as mock_clipboard_func:
            mock_clipboard = Mock()
            mock_mime_data = Mock()
            mock_mime_data.hasImage.return_value = True
            mock_clipboard.mimeData.return_value = mock_mime_data
            mock_clipboard.image.return_value = sample_qimage
            mock_clipboard_func.return_value = mock_clipboard
            
            result = handler.get_image()
            
            assert result is not None
            assert isinstance(result, Image.Image)
            assert result.size == (100, 100)
    
    def test_get_image_without_image(self, handler):
        """测试从剪贴板获取图片 - 无图片时"""
        with patch('PyQt6.QtWidgets.QApplication.clipboard') as mock_clipboard_func:
            mock_clipboard = Mock()
            mock_mime_data = Mock()
            mock_mime_data.hasImage.return_value = False
            mock_clipboard.mimeData.return_value = mock_mime_data
            mock_clipboard_func.return_value = mock_clipboard
            
            result = handler.get_image()
            
            assert result is None
    
    def test_get_image_null_image(self, handler):
        """测试从剪贴板获取图片 - 空图片"""
        with patch('PyQt6.QtWidgets.QApplication.clipboard') as mock_clipboard_func:
            mock_clipboard = Mock()
            mock_mime_data = Mock()
            mock_mime_data.hasImage.return_value = True
            
            null_qimage = QImage()  # 空图片
            mock_clipboard.image.return_value = null_qimage
            mock_clipboard.mimeData.return_value = mock_mime_data
            mock_clipboard_func.return_value = mock_clipboard
            
            result = handler.get_image()
            
            assert result is None
    
    def test_save_image_png(self, handler, sample_image, tmp_path):
        """测试保存 PNG 格式"""
        output_path = tmp_path / "test.png"
        
        with patch.object(handler, 'get_image', return_value=sample_image):
            result = handler.save_image(str(output_path), format='PNG')
            
            assert result is True
            assert output_path.exists()
            
            # 验证保存的图片
            saved_img = Image.open(output_path)
            assert saved_img.size == (100, 100)
    
    def test_save_image_jpeg(self, handler, tmp_path):
        """测试保存 JPEG 格式（RGBA -> RGB 转换）"""
        # 创建 RGBA 图片
        rgba_img = Image.new('RGBA', (100, 100), color=(255, 0, 0, 128))
        output_path = tmp_path / "test.jpg"
        
        with patch.object(handler, 'get_image', return_value=rgba_img):
            result = handler.save_image(str(output_path), format='JPEG', quality=90)
            
            assert result is True
            assert output_path.exists()
            
            # 验证转换为 RGB
            saved_img = Image.open(output_path)
            assert saved_img.mode == 'RGB'
    
    def test_save_image_no_image(self, handler, tmp_path):
        """测试保存图片 - 剪贴板无图片"""
        output_path = tmp_path / "test.png"
        
        with patch.object(handler, 'get_image', return_value=None):
            result = handler.save_image(str(output_path))
            
            assert result is False
            assert not output_path.exists()
    
    def test_save_image_custom_quality(self, handler, sample_image, tmp_path):
        """测试自定义质量参数"""
        output_path = tmp_path / "test.jpg"
        
        with patch.object(handler, 'get_image', return_value=sample_image):
            result = handler.save_image(str(output_path), format='JPEG', quality=50)
            
            assert result is True
            assert output_path.exists()
    
    def test_set_image_success(self, handler, sample_image, tmp_path):
        """测试复制图片到剪贴板 - 成功"""
        # 创建测试图片文件
        img_path = tmp_path / "test.png"
        sample_image.save(img_path)
        
        with patch('PyQt6.QtWidgets.QApplication.clipboard') as mock_clipboard_func:
            mock_clipboard = Mock()
            mock_clipboard_func.return_value = mock_clipboard
            
            result = handler.set_image(str(img_path))
            
            assert result is True
            mock_clipboard.setMimeData.assert_called_once()
    
    def test_set_image_nonexistent_file(self, handler, tmp_path):
        """测试复制图片到剪贴板 - 文件不存在"""
        img_path = tmp_path / "nonexistent.png"
        
        result = handler.set_image(str(img_path))
        
        assert result is False
    
    def test_format_case_insensitive(self, handler, sample_image, tmp_path):
        """测试格式大小写不敏感"""
        output_path1 = tmp_path / "test1.png"
        output_path2 = tmp_path / "test2.png"
        
        with patch.object(handler, 'get_image', return_value=sample_image):
            # 使用小写格式
            result1 = handler.save_image(str(output_path1), format='png')
            assert result1 is True
            assert output_path1.exists()
            
            # 使用大写格式
            result2 = handler.save_image(str(output_path2), format='PNG')
            assert result2 is True
            assert output_path2.exists()
    
    def test_qimage_to_pil_conversion(self, handler, sample_qimage):
        """测试 QImage 到 PIL Image 的转换"""
        pil_image = handler._qimage_to_pil(sample_qimage)
        
        assert pil_image is not None
        assert isinstance(pil_image, Image.Image)
        assert pil_image.size == (100, 100)

    def test_get_qimage_with_image(self, handler, sample_qimage):
        """测试直接从剪贴板获取原生 QImage - 有图片时"""
        with patch('PyQt6.QtWidgets.QApplication.clipboard') as mock_clipboard_func:
            mock_clipboard = Mock()
            mock_mime_data = Mock()
            mock_mime_data.hasImage.return_value = True
            mock_clipboard.mimeData.return_value = mock_mime_data
            mock_clipboard.image.return_value = sample_qimage
            mock_clipboard_func.return_value = mock_clipboard

            result = handler.get_qimage()

            assert result is not None
            assert isinstance(result, QImage)
            assert not result.isNull()
            assert (result.width(), result.height()) == (100, 100)

    def test_get_qimage_without_image_and_null_image(self, handler):
        """测试 get_qimage 在无图片和空图片时返回 None"""
        with patch('PyQt6.QtWidgets.QApplication.clipboard') as mock_clipboard_func:
            mock_clipboard = Mock()
            mock_mime_data = Mock()
            mock_mime_data.hasImage.return_value = False
            mock_clipboard.mimeData.return_value = mock_mime_data
            mock_clipboard_func.return_value = mock_clipboard
            assert handler.get_qimage() is None

            mock_mime_data.hasImage.return_value = True
            mock_clipboard.image.return_value = QImage()
            assert handler.get_qimage() is None

    @pytest.mark.parametrize(
        "qformat,expected_rgba",
        [
            (QImage.Format.Format_RGB32, (18, 52, 86, 255)),
            (QImage.Format.Format_ARGB32, (18, 52, 86, 128)),
            (QImage.Format.Format_RGBA8888, (18, 52, 86, 128)),
        ],
    )
    def test_qimage_to_pil_exact_pixels_across_formats(self, handler, qformat, expected_rgba):
        """测试 Format_RGB32/Format_ARGB32/Format_RGBA8888 转换的 RGB 与 Alpha 像素准确性"""
        qimg = QImage(4, 3, qformat)
        r, g, b, a = expected_rgba
        qimg.fill(QColor(r, g, b, a))
        # 设置一个不同颜色像素以验证坐标与通道顺序无互换
        qimg.setPixelColor(2, 1, QColor(200, 100, 50, a))

        pil_img = handler._qimage_to_pil(qimg)

        assert pil_img.mode == "RGBA"
        assert pil_img.size == (4, 3)
        assert pil_img.getpixel((0, 0)) == expected_rgba
        assert pil_img.getpixel((2, 1)) == (200, 100, 50, a)

    def test_qimage_to_pil_respects_row_stride_and_owns_memory(self, handler):
        """测试非紧凑行步长 (bytesPerLine > width * 4) 与释放 QImage 后的内存安全性"""
        width, height = 5, 3
        stride = 32  # 大于 width * 4 = 20，每行含 12 字节填充
        raw_buf = bytearray(stride * height)
        for y in range(height):
            for x in range(width):
                offset = y * stride + x * 4
                raw_buf[offset : offset + 4] = bytes([x * 40, y * 80, 123, 210])
            # 填充非零脏字节，若未按 stride 跳过则会污染后续行
            raw_buf[y * stride + width * 4 : (y + 1) * stride] = b"\xAA" * (stride - width * 4)

        qimg = QImage(raw_buf, width, height, stride, QImage.Format.Format_RGBA8888)
        assert qimg.bytesPerLine() == stride

        pil_img = handler._qimage_to_pil(qimg)

        # 销毁源 QImage 与底层缓冲区，验证返回的 PIL Image 独立拥有像素内存
        del qimg
        raw_buf[:] = b"\x00" * len(raw_buf)
        del raw_buf
        gc.collect()

        assert pil_img.size == (width, height)
        for y in range(height):
            for x in range(width):
                assert pil_img.getpixel((x, y)) == (x * 40, y * 80, 123, 210)

    def test_qimage_to_pil_does_not_use_png_roundtrip(self, handler):
        """回归护栏：确保 _qimage_to_pil 不再调用 QImage.save 进行 PNG 往返编码"""
        qimg = QImage(16, 16, QImage.Format.Format_ARGB32)
        qimg.fill(QColor(10, 20, 30, 200))

        with patch.object(QImage, "save", side_effect=AssertionError("禁止在 _qimage_to_pil 中进行 PNG 编码往返")):
            pil_img = handler._qimage_to_pil(qimg)

        assert pil_img.getpixel((0, 0)) == (10, 20, 30, 200)

    def test_qimage_to_pil_null_raises(self, handler):
        """空 QImage 转换应抛出 ValueError"""
        with pytest.raises(ValueError):
            handler._qimage_to_pil(QImage())

    @pytest.mark.parametrize("fmt,ext", [
        ("PNG", "png"),
        ("JPG", "jpg"),
        ("JPEG", "jpeg"),
        ("BMP", "bmp"),
        ("WEBP", "webp"),
    ])
    def test_save_image_with_cached_qimage_skips_clipboard(self, handler, tmp_path, fmt, ext):
        """传入已缓存 QImage 时应直接保存各目标格式且不再读取剪贴板"""
        qimg = QImage(32, 24, QImage.Format.Format_ARGB32)
        qimg.fill(QColor(12, 34, 56, 180))
        output_path = tmp_path / f"cached.{ext}"

        with patch("PyQt6.QtWidgets.QApplication.clipboard", side_effect=AssertionError("不应重新读取剪贴板")):
            result = handler.save_image(str(output_path), format=fmt, quality=85, image=qimg)

        assert result is True
        assert output_path.exists()
        saved = Image.open(output_path)
        assert saved.size == (32, 24)
        if fmt in ("JPG", "JPEG"):
            assert saved.mode == "RGB"

    def test_save_image_with_cached_pil_and_null_qimage(self, handler, sample_image, tmp_path):
        """传入已缓存 PIL Image 应直接保存；传入空 QImage 应返回 False"""
        output_path = tmp_path / "cached_pil.png"
        with patch.object(handler, "get_image", side_effect=AssertionError("不应重新读取剪贴板")):
            assert handler.save_image(str(output_path), format="PNG", image=sample_image) is True
            assert output_path.exists()

            null_path = tmp_path / "null.png"
            assert handler.save_image(str(null_path), format="PNG", image=QImage()) is False
            assert not null_path.exists()

    def test_load_image_file_valid_and_worker_thread_safe(self, handler, sample_image, tmp_path):
        """load_image_file 应能解码有效图片文件并可在后台线程安全调用"""
        img_path = tmp_path / "valid.png"
        sample_image.save(img_path)

        loaded = {}
        worker_errors = []

        def _run():
            try:
                loaded["image"] = handler.load_image_file(str(img_path))
            except Exception as exc:
                worker_errors.append(exc)

        t = threading.Thread(target=_run)
        t.start()
        t.join(timeout=5)

        assert not worker_errors
        assert isinstance(loaded.get("image"), QImage)
        assert not loaded["image"].isNull()
        assert (loaded["image"].width(), loaded["image"].height()) == (100, 100)

    def test_load_image_file_missing_and_invalid(self, handler, tmp_path):
        """load_image_file 对不存在或损坏的图片文件应返回 None"""
        assert handler.load_image_file(str(tmp_path / "missing.png")) is None
        assert handler.load_image_file("") is None

        corrupt_path = tmp_path / "corrupt.png"
        corrupt_path.write_bytes(b"not-a-valid-image-payload")
        assert handler.load_image_file(str(corrupt_path)) is None

    def test_set_qimage_with_and_without_file_url(self, handler, sample_qimage, tmp_path):
        """set_qimage 应构造 QMimeData 并根据 image_path 决定是否附带文件 URL"""
        img_path = tmp_path / "pic.png"
        img_path.write_bytes(b"")

        with patch("PyQt6.QtWidgets.QApplication.clipboard") as mock_clipboard_func:
            mock_clipboard = Mock()
            mock_clipboard_func.return_value = mock_clipboard

            assert handler.set_qimage(sample_qimage, image_path=str(img_path)) is True
            mock_clipboard.setMimeData.assert_called_once()
            mime_with_url = mock_clipboard.setMimeData.call_args[0][0]
            assert mime_with_url.hasImage() is True
            assert len(mime_with_url.urls()) == 1
            assert Path(mime_with_url.urls()[0].toLocalFile()) == img_path.resolve()

            mock_clipboard.reset_mock()
            assert handler.set_qimage(sample_qimage) is True
            mock_clipboard.setMimeData.assert_called_once()
            mime_no_url = mock_clipboard.setMimeData.call_args[0][0]
            assert mime_no_url.hasImage() is True
            assert mime_no_url.urls() == []

    def test_set_qimage_null_or_none_returns_false(self, handler):
        """set_qimage 传入 None 或空 QImage 时应返回 False 且不写入剪贴板"""
        with patch("PyQt6.QtWidgets.QApplication.clipboard") as mock_clipboard_func:
            mock_clipboard = Mock()
            mock_clipboard_func.return_value = mock_clipboard

            assert handler.set_qimage(None) is False
            assert handler.set_qimage(QImage()) is False
            mock_clipboard.setMimeData.assert_not_called()


def _wait_for(predicate, timeout=5.0):
    """在测试中泵送 Qt 事件循环直至 predicate 返回 True"""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise TimeoutError("Timed out waiting for condition")
        QApplication.processEvents()
        time.sleep(0.01)
    QApplication.processEvents()


def _cleanup_page(page: ClipboardInterface):
    if page.thread is not None and page.thread.isRunning():
        page.thread.cancel()
        _wait_for(lambda: not is_busy(page), timeout=5.0)
    page.close()
    page.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


class TestClipboardInterface:
    """ClipboardInterface 预览、保存与异步 WorkerThread 回归测试"""

    def test_refresh_preview_uses_native_qimage_without_png_roundtrip(self, qapp):
        """refresh_preview 应使用原生 QImage 渲染预览并缓存，禁止 PIL.save / QImage.fromData"""
        qimg = QImage(120, 80, QImage.Format.Format_ARGB32)
        qimg.fill(QColor(45, 90, 135, 255))

        with patch("ui.interfaces.utils.clipboard_interface.QTimer.singleShot"):
            page = ClipboardInterface()

        try:
            with (
                patch.object(page.handler, "get_qimage", return_value=qimg) as mock_get_qimage,
                patch.object(page.handler, "get_image", side_effect=AssertionError("预览不应调用 get_image")),
                patch.object(Image.Image, "save", side_effect=AssertionError("预览不应调用 PIL Image.save")),
                patch.object(QImage, "fromData", side_effect=AssertionError("预览不应调用 QImage.fromData")),
            ):
                page.refresh_preview()

            mock_get_qimage.assert_called_once()
            assert page.current_image is qimg
            assert page.title.text() == "剪贴板图片 (120x80)"
            assert page.save_btn.isEnabled() is True
        finally:
            _cleanup_page(page)

    def test_save_to_file_passes_cached_qimage_without_rereading_clipboard(self, qapp, tmp_path):
        """save_to_file 应在 WorkerThread 中保存缓存 QImage，不重读剪贴板，并在运行期禁用控件"""
        qimg = QImage(64, 48, QImage.Format.Format_RGBA8888)
        qimg.fill(QColor(100, 150, 200, 255))
        output_path = tmp_path / "exported.jpg"

        with patch("ui.interfaces.utils.clipboard_interface.QTimer.singleShot"):
            page = ClipboardInterface()

        try:
            page.current_image = qimg
            page.save_btn.setEnabled(True)
            page.save_fmt_combo.setCurrentText("JPG")

            gui_thread = QApplication.instance().thread()
            worker_threads = []
            started = threading.Event()
            release = threading.Event()
            orig_save = page.handler.save_image

            def wrapped_save(*args, **kwargs):
                worker_threads.append(QThread.currentThread())
                started.set()
                release.wait(timeout=5)
                return orig_save(*args, **kwargs)

            with (
                patch(
                    "ui.interfaces.utils.clipboard_interface.QFileDialog.getSaveFileName",
                    return_value=(str(output_path), "Image (*.jpg)"),
                ),
                patch.object(page.handler, "save_image", side_effect=wrapped_save),
                patch("ui.interfaces.utils.clipboard_interface.notify_success") as mock_success,
                patch("PyQt6.QtWidgets.QApplication.clipboard", side_effect=AssertionError("保存不应重新读取剪贴板")),
            ):
                page.save_to_file()
                assert started.wait(timeout=5)
                assert is_busy(page) is True
                assert page.save_btn.isEnabled() is False
                assert page.refresh_btn.isEnabled() is False
                assert page.save_fmt_combo.isEnabled() is False
                assert page.drop_area.isEnabled() is False
                assert page.pick_btn.isEnabled() is False

                release.set()
                _wait_for(lambda: mock_success.called)

            assert len(worker_threads) == 1
            assert worker_threads[0] is not gui_thread
            assert is_busy(page) is False
            assert page.save_btn.isEnabled() is True
            assert page.refresh_btn.isEnabled() is True
            assert page.save_fmt_combo.isEnabled() is True
            assert page.drop_area.isEnabled() is True
            assert page.pick_btn.isEnabled() is True
            assert output_path.exists()
            mock_success.assert_called_once()
            saved = Image.open(output_path)
            assert saved.size == (64, 48)
            assert saved.mode == "RGB"
        finally:
            _cleanup_page(page)

    def test_save_to_file_snapshot_isolated_from_current_image_changes(self, qapp, tmp_path):
        """后台保存期间替换 page.current_image 不应影响正在写入的快照"""
        original = QImage(32, 32, QImage.Format.Format_RGBA8888)
        original.fill(QColor(255, 0, 0, 255))
        output_path = tmp_path / "snapshot.png"

        with patch("ui.interfaces.utils.clipboard_interface.QTimer.singleShot"):
            page = ClipboardInterface()

        try:
            page.current_image = original
            page.save_btn.setEnabled(True)
            started = threading.Event()
            release = threading.Event()
            orig_save = page.handler.save_image

            def slow_save(*args, **kwargs):
                started.set()
                release.wait(timeout=5)
                return orig_save(*args, **kwargs)

            with (
                patch(
                    "ui.interfaces.utils.clipboard_interface.QFileDialog.getSaveFileName",
                    return_value=(str(output_path), "Image (*.png)"),
                ),
                patch.object(page.handler, "save_image", side_effect=slow_save),
                patch("ui.interfaces.utils.clipboard_interface.notify_success") as mock_success,
            ):
                page.save_to_file()
                assert started.wait(timeout=5)
                # 替换 current_image 为不同尺寸和颜色的图片
                replacement = QImage(10, 10, QImage.Format.Format_RGBA8888)
                replacement.fill(QColor(0, 255, 0, 255))
                page.current_image = replacement
                release.set()
                _wait_for(lambda: mock_success.called)

            saved = Image.open(output_path)
            assert saved.size == (32, 32)
            assert saved.getpixel((0, 0))[:3] == (255, 0, 0)
        finally:
            _cleanup_page(page)

    def test_save_to_file_failure_error_and_cancelled_reenables_controls(self, qapp, tmp_path):
        """save_to_file 返回 False、抛出异常或被取消后，控件均应恢复可用"""
        qimg = QImage(32, 32, QImage.Format.Format_RGBA8888)
        qimg.fill(QColor(10, 20, 30, 255))
        output_path = tmp_path / "out.png"

        with patch("ui.interfaces.utils.clipboard_interface.QTimer.singleShot"):
            page = ClipboardInterface()

        try:
            page.current_image = qimg
            page.save_btn.setEnabled(True)

            # 1) save_image 返回 False
            with (
                patch(
                    "ui.interfaces.utils.clipboard_interface.QFileDialog.getSaveFileName",
                    return_value=(str(output_path), "Image (*.png)"),
                ),
                patch.object(page.handler, "save_image", return_value=False),
                patch("ui.interfaces.utils.clipboard_interface.notify_error") as mock_err,
            ):
                page.save_to_file()
                _wait_for(lambda: mock_err.called)
            assert is_busy(page) is False
            assert page.save_btn.isEnabled() is True
            assert page.refresh_btn.isEnabled() is True

            # 2) save_image 抛出异常 -> WorkerThread.error
            with (
                patch(
                    "ui.interfaces.utils.clipboard_interface.QFileDialog.getSaveFileName",
                    return_value=(str(output_path), "Image (*.png)"),
                ),
                patch.object(page.handler, "save_image", side_effect=RuntimeError("disk full")),
                patch("ui.interfaces.utils.clipboard_interface.notify_error") as mock_err,
            ):
                page.save_to_file()
                _wait_for(lambda: mock_err.called)
            assert is_busy(page) is False
            assert page.save_btn.isEnabled() is True
            assert page.refresh_btn.isEnabled() is True

            # 3) WorkerThread.cancel() -> cancelled
            started = threading.Event()
            release = threading.Event()

            def blocking_save(*args, **kwargs):
                started.set()
                release.wait(timeout=5)
                return True

            with (
                patch(
                    "ui.interfaces.utils.clipboard_interface.QFileDialog.getSaveFileName",
                    return_value=(str(output_path), "Image (*.png)"),
                ),
                patch.object(page.handler, "save_image", side_effect=blocking_save),
                patch("ui.interfaces.utils.clipboard_interface.notify_success") as mock_success,
                patch("ui.interfaces.utils.clipboard_interface.notify_error") as mock_err,
            ):
                page.save_to_file()
                assert started.wait(timeout=5)
                page.thread.cancel()
                release.set()
                _wait_for(lambda: not is_busy(page) and page.thread is None)
            mock_success.assert_not_called()
            mock_err.assert_not_called()
            assert page.save_btn.isEnabled() is True
            assert page.refresh_btn.isEnabled() is True
        finally:
            _cleanup_page(page)

    def test_copy_file_to_clipboard_decodes_on_worker_and_sets_clipboard_on_gui_thread(self, qapp, tmp_path):
        """copy_file_to_clipboard 应在工作线程解码、主线程写剪贴板并直接更新预览（不再读剪贴板）"""
        img_path = tmp_path / "source.png"
        Image.new("RGB", (80, 60), color=(12, 180, 90)).save(img_path)

        with patch("ui.interfaces.utils.clipboard_interface.QTimer.singleShot"):
            page = ClipboardInterface()

        try:
            gui_thread = QApplication.instance().thread()
            decode_threads = []
            clipboard_threads = []
            started = threading.Event()
            release = threading.Event()

            orig_load = page.handler.load_image_file
            orig_set_qimage = page.handler.set_qimage

            def wrapped_load(path):
                decode_threads.append(QThread.currentThread())
                started.set()
                release.wait(timeout=5)
                return orig_load(path)

            def wrapped_set_qimage(image, image_path=None):
                clipboard_threads.append(QThread.currentThread())
                return orig_set_qimage(image, image_path=image_path)

            with (
                patch.object(page.handler, "load_image_file", side_effect=wrapped_load),
                patch.object(page.handler, "set_qimage", side_effect=wrapped_set_qimage),
                patch.object(page.handler, "get_qimage", side_effect=AssertionError("复制完成后不应再读剪贴板")),
                patch("PyQt6.QtWidgets.QApplication.clipboard") as mock_clipboard_func,
                patch("ui.interfaces.utils.clipboard_interface.notify_success") as mock_success,
            ):
                mock_clipboard = Mock()
                mock_clipboard_func.return_value = mock_clipboard

                page.copy_file_to_clipboard([str(img_path)])
                assert started.wait(timeout=5)
                assert is_busy(page) is True
                assert page.refresh_btn.isEnabled() is False
                assert page.drop_area.isEnabled() is False
                assert page.pick_btn.isEnabled() is False

                release.set()
                _wait_for(lambda: mock_success.called)

            assert len(decode_threads) == 1
            assert decode_threads[0] is not gui_thread
            assert len(clipboard_threads) == 1
            assert clipboard_threads[0] is gui_thread
            mock_clipboard.setMimeData.assert_called_once()
            assert is_busy(page) is False
            assert page.current_image is not None
            assert (page.current_image.width(), page.current_image.height()) == (80, 60)
            assert page.title.text() == "剪贴板图片 (80x60)"
            assert page.save_btn.isEnabled() is True
            assert page.refresh_btn.isEnabled() is True
            assert page.drop_area.isEnabled() is True
            assert page.pick_btn.isEnabled() is True
        finally:
            _cleanup_page(page)

    def test_copy_file_to_clipboard_failure_error_and_cancelled_reenables_controls(self, qapp, tmp_path):
        """copy_file_to_clipboard 失败、异常或取消后应恢复控件且无图时保持保存按钮禁用"""
        missing_path = tmp_path / "missing.png"

        with patch("ui.interfaces.utils.clipboard_interface.QTimer.singleShot"):
            page = ClipboardInterface()

        try:
            assert page.current_image is None

            # 1) 文件不存在 -> load_image_file 返回 None
            with patch("ui.interfaces.utils.clipboard_interface.notify_error") as mock_err:
                page.copy_file_to_clipboard([str(missing_path)])
                _wait_for(lambda: mock_err.called)
            assert is_busy(page) is False
            assert page.refresh_btn.isEnabled() is True
            assert page.pick_btn.isEnabled() is True
            assert page.drop_area.isEnabled() is True
            assert page.save_btn.isEnabled() is False

            # 2) load_image_file 抛出异常 -> WorkerThread.error
            with (
                patch.object(page.handler, "load_image_file", side_effect=OSError("io error")),
                patch("ui.interfaces.utils.clipboard_interface.notify_error") as mock_err,
            ):
                page.copy_file_to_clipboard([str(missing_path)])
                _wait_for(lambda: mock_err.called)
            assert is_busy(page) is False
            assert page.refresh_btn.isEnabled() is True
            assert page.save_btn.isEnabled() is False

            # 3) WorkerThread.cancel() -> cancelled
            started = threading.Event()
            release = threading.Event()

            def blocking_load(path):
                started.set()
                release.wait(timeout=5)
                return None

            with (
                patch.object(page.handler, "load_image_file", side_effect=blocking_load),
                patch("ui.interfaces.utils.clipboard_interface.notify_error") as mock_err,
            ):
                page.copy_file_to_clipboard([str(missing_path)])
                assert started.wait(timeout=5)
                page.thread.cancel()
                release.set()
                _wait_for(lambda: not is_busy(page) and page.thread is None)
            mock_err.assert_not_called()
            assert page.refresh_btn.isEnabled() is True
            assert page.pick_btn.isEnabled() is True
            assert page.save_btn.isEnabled() is False
        finally:
            _cleanup_page(page)

    def test_busy_guards_block_concurrent_actions(self, qapp, tmp_path):
        """后台任务运行期间，refresh_preview / save_to_file / copy_file_to_clipboard / pick_file_to_copy 应被拦截"""
        qimg = QImage(32, 32, QImage.Format.Format_RGBA8888)
        qimg.fill(QColor(10, 20, 30, 255))
        output_path = tmp_path / "busy.png"

        with patch("ui.interfaces.utils.clipboard_interface.QTimer.singleShot"):
            page = ClipboardInterface()

        try:
            page.current_image = qimg
            page.save_btn.setEnabled(True)
            started = threading.Event()
            release = threading.Event()

            def blocking_save(*args, **kwargs):
                started.set()
                release.wait(timeout=5)
                return True

            with (
                patch(
                    "ui.interfaces.utils.clipboard_interface.QFileDialog.getSaveFileName",
                    return_value=(str(output_path), "Image (*.png)"),
                ) as mock_save_dialog,
                patch(
                    "ui.interfaces.utils.clipboard_interface.QFileDialog.getOpenFileName",
                    return_value=(str(output_path), "Images (*.png)"),
                ) as mock_open_dialog,
                patch.object(page.handler, "save_image", side_effect=blocking_save),
                patch.object(page.handler, "get_qimage") as mock_get_qimage,
                patch.object(page.handler, "load_image_file") as mock_load_file,
                patch("ui.interfaces.utils.clipboard_interface.notify_success") as mock_success,
            ):
                page.save_to_file()
                assert started.wait(timeout=5)
                active_thread = page.thread

                # 运行期间触发所有操作均应被 is_busy(self) 拦截
                page.refresh_preview()
                page.save_to_file()
                page.copy_file_to_clipboard([str(output_path)])
                page.pick_file_to_copy()

                assert page.thread is active_thread
                mock_get_qimage.assert_not_called()
                mock_load_file.assert_not_called()
                mock_open_dialog.assert_not_called()
                assert mock_save_dialog.call_count == 1

                release.set()
                _wait_for(lambda: mock_success.called)
        finally:
            _cleanup_page(page)

    def test_non_blocking_return_latency_on_4k_image(self, qapp, tmp_path):
        """4K 图片保存与复制调用应在 UI 线程非阻塞立即返回，并在后台完成 I/O"""
        qimg_4k = QImage(3840, 2160, QImage.Format.Format_RGBA8888)
        qimg_4k.fill(QColor(64, 128, 192, 255))
        save_path = tmp_path / "out_4k.png"

        with patch("ui.interfaces.utils.clipboard_interface.QTimer.singleShot"):
            page = ClipboardInterface()

        try:
            page.current_image = qimg_4k
            page.save_btn.setEnabled(True)
            page.save_fmt_combo.setCurrentText("PNG")

            with (
                patch(
                    "ui.interfaces.utils.clipboard_interface.QFileDialog.getSaveFileName",
                    return_value=(str(save_path), "Image (*.png)"),
                ),
                patch("ui.interfaces.utils.clipboard_interface.notify_success") as mock_save_ok,
            ):
                t0 = time.perf_counter()
                page.save_to_file()
                save_return_ms = (time.perf_counter() - t0) * 1000.0
                _wait_for(lambda: mock_save_ok.called, timeout=15.0)

            assert save_path.exists()
            assert save_return_ms < 100.0, f"save_to_file blocked UI thread for {save_return_ms:.1f} ms"

            with (
                patch("PyQt6.QtWidgets.QApplication.clipboard") as mock_clipboard_func,
                patch("ui.interfaces.utils.clipboard_interface.notify_success") as mock_copy_ok,
            ):
                mock_clipboard_func.return_value = Mock()
                t1 = time.perf_counter()
                page.copy_file_to_clipboard([str(save_path)])
                copy_return_ms = (time.perf_counter() - t1) * 1000.0
                _wait_for(lambda: mock_copy_ok.called, timeout=15.0)

            assert copy_return_ms < 100.0, f"copy_file_to_clipboard blocked UI thread for {copy_return_ms:.1f} ms"
            assert page.title.text() == "剪贴板图片 (3840x2160)"
        finally:
            _cleanup_page(page)
