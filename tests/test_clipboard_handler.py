"""剪贴板图片处理功能测试"""
import gc
import pytest
from unittest.mock import Mock, patch, MagicMock
from PIL import Image
from PyQt6.QtGui import QImage, QColor
from PyQt6.QtWidgets import QApplication

from core.features.image.clipboard_handler import ClipboardImageHandler
from ui.interfaces.utils.clipboard_interface import ClipboardInterface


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


class TestClipboardInterface:
    """ClipboardInterface 预览与保存路径回归测试"""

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
            page.deleteLater()
            QApplication.processEvents()

    def test_save_to_file_passes_cached_qimage_without_rereading_clipboard(self, qapp, tmp_path):
        """save_to_file 应将缓存的 QImage 传入 save_image，保存阶段不再读取剪贴板"""
        qimg = QImage(64, 48, QImage.Format.Format_RGBA8888)
        qimg.fill(QColor(100, 150, 200, 255))
        output_path = tmp_path / "exported.jpg"

        with patch("ui.interfaces.utils.clipboard_interface.QTimer.singleShot"):
            page = ClipboardInterface()

        try:
            page.current_image = qimg
            page.save_fmt_combo.setCurrentText("JPG")

            with (
                patch(
                    "ui.interfaces.utils.clipboard_interface.QFileDialog.getSaveFileName",
                    return_value=(str(output_path), "Image (*.jpg)"),
                ),
                patch("ui.interfaces.utils.clipboard_interface.notify_success") as mock_success,
                patch("PyQt6.QtWidgets.QApplication.clipboard", side_effect=AssertionError("保存不应重新读取剪贴板")),
            ):
                page.save_to_file()

            assert output_path.exists()
            mock_success.assert_called_once()
            saved = Image.open(output_path)
            assert saved.size == (64, 48)
            assert saved.mode == "RGB"
        finally:
            page.deleteLater()
            QApplication.processEvents()
