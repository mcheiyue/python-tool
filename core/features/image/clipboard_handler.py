# 分层豁免（PERMANENT，见 tests/test_layering.py）：QMimeData/QApplication 剪贴板桥即功能本体，剥离 Qt 需引入无收益抽象
from typing import Optional, Union
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QImage
from PyQt6.QtCore import QMimeData, QUrl
from PIL import Image
import os

class ClipboardImageHandler:
    """剪贴板图片处理器"""

    def get_qimage(self) -> Optional[QImage]:
        """直接从剪贴板获取原生 QImage（避免 PNG 序列化开销）"""
        clipboard = QApplication.clipboard()
        mime_data = clipboard.mimeData()

        if mime_data and mime_data.hasImage():
            qimage = clipboard.image()
            if not qimage.isNull():
                return qimage
        return None

    def get_image(self) -> Optional[Image.Image]:
        """从剪贴板获取图片 (返回 PIL Image)"""
        qimage = self.get_qimage()
        if qimage is not None:
            return self._qimage_to_pil(qimage)
        return None
    
    def load_image_file(self, image_path: str) -> Optional[QImage]:
        """从磁盘解码图片文件为 QImage（线程安全，可在工作线程调用）"""
        if not image_path or not os.path.exists(image_path):
            return None

        try:
            image = QImage(image_path)
            if image.isNull():
                return None
            return image
        except Exception:
            return None

    def set_qimage(self, image: Optional[QImage], image_path: Optional[str] = None) -> bool:
        """将 QImage（及可选文件路径）写入剪贴板（必须在 GUI 主线程调用）"""
        if image is None or not isinstance(image, QImage) or image.isNull():
            return False

        try:
            mime_data = QMimeData()
            mime_data.setImageData(image)

            # 设置文件路径 (支持在资源管理器中粘贴)
            if image_path:
                url = QUrl.fromLocalFile(os.path.abspath(image_path))
                mime_data.setUrls([url])

            QApplication.clipboard().setMimeData(mime_data)
            return True
        except Exception:
            return False

    def set_image(self, image_path: str) -> bool:
        """将图片文件复制到剪贴板"""
        image = self.load_image_file(image_path)
        if image is None:
            return False
        return self.set_qimage(image, image_path=image_path)

    def save_image(
        self,
        output_path: str,
        format: str = 'PNG',
        quality: int = 95,
        image: Optional[Union[QImage, Image.Image]] = None,
    ) -> bool:
        """保存图片到文件；传入已缓存的 QImage/PIL.Image 时直接保存，否则从剪贴板读取"""
        if image is None:
            img = self.get_image()
        elif isinstance(image, QImage):
            if image.isNull():
                return False
            img = self._qimage_to_pil(image)
        elif isinstance(image, Image.Image):
            img = image
        else:
            return False

        if img is None:
            return False
            
        try:
            fmt_upper = format.upper()
            pil_format = 'JPEG' if fmt_upper == 'JPG' else fmt_upper
            save_kwargs = {}
            if pil_format == 'JPEG':
                if img.mode in ('RGBA', 'LA', 'P'):
                    img = img.convert('RGB')
                save_kwargs['quality'] = quality
                
            img.save(output_path, format=pil_format, **save_kwargs)
            return True
        except Exception:
            return False

    def _qimage_to_pil(self, qimage: QImage) -> Image.Image:
        """通过原始 RGBA 缓冲区将 QImage 转换为独立拥有内存的 PIL Image"""
        if qimage.isNull():
            raise ValueError("Cannot convert null QImage to PIL Image")

        if qimage.format() != QImage.Format.Format_RGBA8888:
            qimage = qimage.convertToFormat(QImage.Format.Format_RGBA8888)

        width = qimage.width()
        height = qimage.height()
        stride = qimage.bytesPerLine()
        ptr = qimage.constBits()
        ptr.setsize(stride * height)

        # Image.frombytes 会将像素数据拷贝到 Pillow 独立缓冲区，并按 stride 正确跳过行填充字节
        return Image.frombytes("RGBA", (width, height), memoryview(ptr), "raw", "RGBA", stride, 1)