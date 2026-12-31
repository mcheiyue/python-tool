"""
设计系统常量定义
Design System Constants
"""

class Spacing:
    """间距常量"""
    XS = 4    # 超小间距
    SM = 8    # 小间距
    MD = 16   # 中等间距 (标准组件间距)
    LG = 24   # 大间距 (区块间距)
    XL = 32   # 超大间距

class Margins:
    """边距常量"""
    # 主页面边距 (Left, Top, Right, Bottom)
    PAGE = (24, 24, 24, 24)
    
    # 卡片内边距
    CARD = (16, 16, 16, 16)
    
    # 弹窗内边距
    POPUP = (20, 20, 20, 20)
    
    # 无边距
    ZERO = (0, 0, 0, 0)

class FontSize:
    """字体大小"""
    TITLE = 18      # 页面标题
    SUBTITLE = 14   # 副标题/卡片标题
    BODY = 12       # 正文
    CAPTION = 10    # 辅助文字/说明
    CODE = 13       # 代码/等宽字体

import weakref

from PyQt6 import sip
from qfluentwidgets import isDarkTheme, qconfig


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    value = hex_color.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        raise ValueError(f"Expected 3- or 6-digit hex color, got {hex_color!r}")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def relative_luminance(hex_color: str) -> float:
    """Compute WCAG 2.2 relative luminance for an sRGB hex color."""
    r, g, b = (channel / 255.0 for channel in _hex_to_rgb(hex_color))

    def _linearize(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _linearize(r) + 0.7152 * _linearize(g) + 0.0722 * _linearize(b)


def contrast_ratio(foreground: str, background: str) -> float:
    """Compute WCAG 2.2 contrast ratio between two sRGB hex colors."""
    lum1 = relative_luminance(foreground)
    lum2 = relative_luminance(background)
    lighter, darker = (lum1, lum2) if lum1 >= lum2 else (lum2, lum1)
    return (lighter + 0.05) / (darker + 0.05)


def adaptive_outline_colors(swatch_hex: str) -> tuple[str, str]:
    """Return (primary, secondary) high-contrast outline colors (#000000 / #FFFFFF) for a swatch."""
    black_ratio = contrast_ratio("#000000", swatch_hex)
    white_ratio = contrast_ratio("#FFFFFF", swatch_hex)
    if black_ratio >= white_ratio:
        return "#000000", "#FFFFFF"
    return "#FFFFFF", "#000000"


class Colors:
    """语义颜色常量 (Light/Dark 适配，均通过 WCAG 2.2 AA 对比度验证)"""

    # 状态色
    ERROR_LIGHT = "#C42B1C"
    ERROR_DARK = "#FF6B6B"

    SUCCESS_LIGHT = "#107C10"
    SUCCESS_DARK = "#73C62E"

    WARNING_LIGHT = "#9D5D00"
    WARNING_DARK = "#FCE100"

    # 文本色
    TEXT_PRIMARY_LIGHT = "#1A1A1A"
    TEXT_PRIMARY_DARK = "#FFFFFF"

    TEXT_MUTED_LIGHT = "#595959"
    TEXT_MUTED_DARK = "#B3B3B3"

    # 表面色
    SURFACE_CARD_LIGHT = "#FFFFFF"
    SURFACE_CARD_DARK = "#2B2B2B"

    SURFACE_HOVER_LIGHT = "#F5F5F5"
    SURFACE_HOVER_DARK = "#353535"

    SURFACE_LOG_LIGHT = "#F8F8F8"
    SURFACE_LOG_DARK = "#262626"

    SURFACE_EDITOR_LIGHT = "#FFFFFF"
    SURFACE_EDITOR_DARK = "#202020"

    # 边框与焦点环 (SC 1.4.11 >= 3.0:1)
    BORDER_LIGHT = "#767676"
    BORDER_DARK = "#8A8A8A"

    FOCUS_RING_LIGHT = "#005A9E"
    FOCUS_RING_DARK = "#60CDFF"

    # 选中态 (SC 1.4.3 >= 4.5:1)
    SELECTION_TEXT_LIGHT = "#005A9E"
    SELECTION_BG_LIGHT = "#E6F2FB"

    SELECTION_TEXT_DARK = "#8AD8FF"
    SELECTION_BG_DARK = "#1F3A52"

    # Markdown 预览语义色
    LINK_LIGHT = "#005A9E"
    LINK_DARK = "#60CDFF"

    CODE_TEXT_LIGHT = "#C7254E"
    CODE_BG_LIGHT = "#F3F3F3"

    CODE_TEXT_DARK = "#F2B89B"
    CODE_BG_DARK = "#353535"

    @staticmethod
    def resolve(light: str, dark: str, dark_mode: bool | None = None) -> str:
        """根据当前主题（或显式 dark_mode）解析颜色令牌。"""
        use_dark = isDarkTheme() if dark_mode is None else dark_mode
        return dark if use_dark else light

    @classmethod
    def error(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.ERROR_LIGHT, cls.ERROR_DARK, dark_mode)

    @classmethod
    def success(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.SUCCESS_LIGHT, cls.SUCCESS_DARK, dark_mode)

    @classmethod
    def warning(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.WARNING_LIGHT, cls.WARNING_DARK, dark_mode)

    @classmethod
    def text_primary(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.TEXT_PRIMARY_LIGHT, cls.TEXT_PRIMARY_DARK, dark_mode)

    @classmethod
    def text_muted(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.TEXT_MUTED_LIGHT, cls.TEXT_MUTED_DARK, dark_mode)

    @classmethod
    def surface_card(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.SURFACE_CARD_LIGHT, cls.SURFACE_CARD_DARK, dark_mode)

    @classmethod
    def surface_hover(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.SURFACE_HOVER_LIGHT, cls.SURFACE_HOVER_DARK, dark_mode)

    @classmethod
    def surface_log(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.SURFACE_LOG_LIGHT, cls.SURFACE_LOG_DARK, dark_mode)

    @classmethod
    def surface_editor(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.SURFACE_EDITOR_LIGHT, cls.SURFACE_EDITOR_DARK, dark_mode)

    @classmethod
    def border(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.BORDER_LIGHT, cls.BORDER_DARK, dark_mode)

    @classmethod
    def focus_ring(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.FOCUS_RING_LIGHT, cls.FOCUS_RING_DARK, dark_mode)

    @classmethod
    def selection_text(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.SELECTION_TEXT_LIGHT, cls.SELECTION_TEXT_DARK, dark_mode)

    @classmethod
    def selection_bg(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.SELECTION_BG_LIGHT, cls.SELECTION_BG_DARK, dark_mode)

    @classmethod
    def link(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.LINK_LIGHT, cls.LINK_DARK, dark_mode)

    @classmethod
    def code_text(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.CODE_TEXT_LIGHT, cls.CODE_TEXT_DARK, dark_mode)

    @classmethod
    def code_bg(cls, dark_mode: bool | None = None) -> str:
        return cls.resolve(cls.CODE_BG_LIGHT, cls.CODE_BG_DARK, dark_mode)


def bind_theme_change(widget, callback, *, apply_now: bool = True):
    """将控件的主题刷新回调绑定到 qconfig.themeChanged / themeChangedFinished，并在控件销毁时自动断开。"""
    widget_ref = weakref.ref(widget)
    is_bound_method = getattr(callback, "__self__", None) is widget
    callback_ref = weakref.WeakMethod(callback) if is_bound_method else None

    def _disconnect(*_args):
        for signal in (qconfig.themeChanged, qconfig.themeChangedFinished):
            try:
                signal.disconnect(_on_theme_changed)
            except (TypeError, RuntimeError):
                pass

    def _on_theme_changed(*_args):
        obj = widget_ref()
        if obj is None or sip.isdeleted(obj):
            _disconnect()
            return
        fn = callback_ref() if callback_ref is not None else callback
        if fn is None:
            _disconnect()
            return
        fn()

    qconfig.themeChanged.connect(_on_theme_changed)
    qconfig.themeChangedFinished.connect(_on_theme_changed)
    widget.destroyed.connect(_disconnect)

    if apply_now:
        callback()

    return _disconnect


def apply_log_text_style(text_edit) -> None:
    """为日志输出框应用适配明暗主题的语义样式，并监听主题切换。"""
    def _update():
        text_edit.setStyleSheet(f"""
            TextEdit {{
                background-color: {Colors.surface_log()};
                color: {Colors.text_primary()};
                border: 1px solid {Colors.border()};
                padding: 1px;
                border-radius: 6px;
            }}
            TextEdit:focus {{
                border: 2px solid {Colors.focus_ring()};
                padding: 0px;
            }}
        """)

    bind_theme_change(text_edit, _update)

class Dimensions:
    """尺寸常量"""
    ICON_SIZE = 24
    BUTTON_HEIGHT = 32
    INPUT_HEIGHT = 32