from typing import Dict, Optional, Tuple

from PyQt6.QtCore import Qt, QByteArray, QRectF
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QIconEngine
from PyQt6.QtSvg import QSvgRenderer
from qfluentwidgets import isDarkTheme


# 模块级缓存：原始 SVG 文本按路径缓存，渲染后的 QPixmap 按 (路径, 颜色, 逻辑宽, 逻辑高, dpr) 缓存
_SVG_TEXT_CACHE: Dict[str, str] = {}
_PIXMAP_CACHE: Dict[Tuple[str, str, int, int, float], QPixmap] = {}


def clear_icon_cache() -> None:
    """清空 SVG 文本缓存与渲染 Pixmap 缓存（主要用于测试隔离）。"""
    _SVG_TEXT_CACHE.clear()
    _PIXMAP_CACHE.clear()


def _resolve_theme_color(color: Optional[str] = None) -> str:
    """解析目标图标颜色：未显式指定时按当前主题返回白色或黑色。"""
    if color is not None:
        return color
    return "#FFFFFF" if isDarkTheme() else "#000000"


def _load_svg_content(svg_path: str) -> str:
    """按路径读取并缓存原始 SVG 文本；读取失败或路径为空时不缓存。"""
    if not svg_path:
        return ""
    cached = _SVG_TEXT_CACHE.get(svg_path)
    if cached is not None:
        return cached
    try:
        with open(svg_path, 'r', encoding='utf-8') as f:
            content = f.read()
    except Exception as e:
        print(f"Error loading SVG {svg_path}: {e}")
        return ""
    if content:
        _SVG_TEXT_CACHE[svg_path] = content
    return content


def render_themed_svg_pixmap(
    svg_path: str,
    width: int,
    height: int,
    dpr: float = 1.0,
    color: Optional[str] = None,
) -> QPixmap:
    """渲染并缓存主题着色后的 SVG Pixmap（支持 HiDPI）。"""
    if not svg_path or width <= 0 or height <= 0:
        return QPixmap()

    logical_w = int(round(width))
    logical_h = int(round(height))
    if logical_w <= 0 or logical_h <= 0:
        return QPixmap()

    scale = float(dpr) if dpr and dpr > 0 else 1.0
    resolved_color = _resolve_theme_color(color)
    cache_key = (svg_path, resolved_color, logical_w, logical_h, scale)

    cached_pixmap = _PIXMAP_CACHE.get(cache_key)
    if cached_pixmap is not None:
        return cached_pixmap

    svg_content = _load_svg_content(svg_path)
    if not svg_content:
        return QPixmap()

    colored_svg = svg_content.replace('currentColor', resolved_color)
    phys_w = max(1, int(round(logical_w * scale)))
    phys_h = max(1, int(round(logical_h * scale)))

    pixmap = QPixmap(phys_w, phys_h)
    pixmap.fill(Qt.GlobalColor.transparent)

    renderer = QSvgRenderer(QByteArray(colored_svg.encode('utf-8')))
    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, 0, phys_w, phys_h))
    painter.end()

    pixmap.setDevicePixelRatio(scale)
    _PIXMAP_CACHE[cache_key] = pixmap
    return pixmap


class ThemedSvgIconEngine(QIconEngine):
    """主题感知的 SVG 图标引擎，复用共享 SVG 文本缓存与渲染 Pixmap 缓存"""

    def __init__(self, svg_path, _svg_content: Optional[str] = None):
        super().__init__()
        self.svg_path = svg_path
        self._svg_content = _svg_content if _svg_content is not None else _load_svg_content(svg_path)

    def _get_colored_svg(self):
        """根据当前主题获取着色后的 SVG 内容"""
        if not self._svg_content:
            return ""
        return self._svg_content.replace('currentColor', _resolve_theme_color())

    def paint(self, painter, rect, mode, state):
        """绘制图标"""
        if painter is None or rect.width() <= 0 or rect.height() <= 0:
            return

        device = painter.device()
        dpr = device.devicePixelRatioF() if device is not None and hasattr(device, "devicePixelRatioF") else 1.0
        pixmap = render_themed_svg_pixmap(self.svg_path, rect.width(), rect.height(), dpr=dpr)
        if pixmap.isNull():
            return

        painter.drawPixmap(
            QRectF(rect.x(), rect.y(), rect.width(), rect.height()),
            pixmap,
            QRectF(0, 0, pixmap.width(), pixmap.height()),
        )

    def pixmap(self, size, mode, state):
        """生成 Pixmap"""
        if size.width() <= 0 or size.height() <= 0:
            return QPixmap()
        return render_themed_svg_pixmap(self.svg_path, size.width(), size.height(), dpr=1.0)

    def scaledPixmap(self, size, mode, state, scale):
        """生成按设备像素比缩放的 HiDPI Pixmap"""
        if size.width() <= 0 or size.height() <= 0:
            return QPixmap()
        return render_themed_svg_pixmap(self.svg_path, size.width(), size.height(), dpr=scale)

    def clone(self):
        """克隆图标引擎，复用已缓存的 SVG 内容避免重复磁盘读取"""
        return ThemedSvgIconEngine(self.svg_path, _svg_content=self._svg_content if self._svg_content else None)

