from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from qfluentwidgets import CardWidget

from ui.design_system import Colors, bind_theme_change


class AccessibleClickableCard(CardWidget):
    """支持键盘导航与焦点指示器的可点击卡片基类。

    统一提供：
    - StrongFocus 焦点策略与手型光标
    - 鼠标左键点击与键盘 Enter / Return / Space 触发的统一 clicked 信号
    - 适配浅色/深色主题、不会被 QSS 或阴影效果裁剪抹除的绘制型焦点环
    - 无障碍名称与描述设置接口
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setBorderRadius(8)
        bind_theme_change(self, self._on_theme_changed, apply_now=False)

    def set_accessible_info(self, name: str, description: str = "") -> None:
        """设置屏幕阅读器可读取的无障碍名称与描述。"""
        self.setAccessibleName(name)
        self.setAccessibleDescription(description)

    def _on_theme_changed(self) -> None:
        self.update()

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        super(CardWidget, self).mouseReleaseEvent(event)
        if (
            self.isEnabled()
            and event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.pos())
        ):
            self.clicked.emit()

    def keyPressEvent(self, event) -> None:
        if (
            self.isEnabled()
            and not event.isAutoRepeat()
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space)
        ):
            event.accept()
            self.clicked.emit()
            return
        super().keyPressEvent(event)

    def _draw_focus_ring(self, painter: QPainter) -> None:
        """在控件边界内部绘制高对比度焦点环，避免被裁剪或被主题样式覆盖。"""
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(Colors.focus_ring()), 2.0)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        ring_rect = QRectF(self.rect()).adjusted(2.0, 2.0, -2.0, -2.0)
        radius = max(0.0, float(self.borderRadius) - 1.0)
        painter.drawRoundedRect(ring_rect, radius, radius)
        painter.restore()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.hasFocus() and self.isEnabled():
            painter = QPainter(self)
            self._draw_focus_ring(painter)
            painter.end()
