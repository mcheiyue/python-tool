from PyQt6.QtWidgets import QWidget, QApplication, QScrollArea
from PyQt6.QtGui import QPainter, QColor, QBrush, QPen, QImage
from PyQt6.QtCore import Qt, QRect, QSize
from qfluentwidgets import InfoBar

from ui.accessibility import apply_accessible_metadata
from ui.design_system import adaptive_outline_colors


class ColorBar(QWidget):
    MIN_SWATCH_WIDTH = 24

    def __init__(self, color_data=None, parent=None):
        super().__init__(parent)
        self.setFixedHeight(50)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.color_data = color_data or []
        self.spacing = 2  # 色块间距
        self.setMouseTracking(True)
        self.hovered_index = -1
        self.focused_index = -1
        self._update_minimum_width()
        self._update_accessibility()

    def _min_required_width(self) -> int:
        n = len(self.color_data)
        if n == 0:
            return 0
        return n * self.MIN_SWATCH_WIDTH + (n - 1) * self.spacing

    def _update_minimum_width(self) -> None:
        self.setMinimumWidth(self._min_required_width())
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        return QSize(max(200, self._min_required_width()), self.height())

    def minimumSizeHint(self) -> QSize:
        return QSize(self._min_required_width(), self.height())

    def set_colors(self, color_data):
        self.color_data = color_data or []
        self.hovered_index = -1
        if self.hasFocus() and self.color_data:
            self.focused_index = min(max(0, self.focused_index), len(self.color_data) - 1)
        else:
            self.focused_index = -1
        self._update_minimum_width()
        self._update_accessibility(self.focused_index if self.hasFocus() else -1)
        self.update()

    def _compute_swatch_rects(self, total_width: int | None = None) -> list[QRect]:
        """计算交互式色块矩形，确保每个可点击色块宽度不小于 MIN_SWATCH_WIDTH (24px)。"""
        n = len(self.color_data)
        if n == 0:
            return []

        min_w = self._min_required_width()
        width = self.width() if total_width is None else total_width
        effective_width = max(width, min_w)
        total_spacing = (n - 1) * self.spacing
        available_width = effective_width - total_spacing
        extra_width = max(0, available_width - n * self.MIN_SWATCH_WIDTH)
        total_prop = sum(max(0.0, float(d.get('proportion', 0.0))) for d in self.color_data)

        rects: list[QRect] = []
        current_x = 0
        for i, data in enumerate(self.color_data):
            if i == n - 1:
                block_width = max(self.MIN_SWATCH_WIDTH, effective_width - current_x)
            else:
                if total_prop > 0:
                    weight = max(0.0, float(data.get('proportion', 0.0))) / total_prop
                else:
                    weight = 1.0 / n
                desired = self.MIN_SWATCH_WIDTH + int(extra_width * weight)
                max_allowed = effective_width - current_x - (n - 1 - i) * (self.MIN_SWATCH_WIDTH + self.spacing)
                block_width = max(self.MIN_SWATCH_WIDTH, min(desired, max_allowed))

            rects.append(QRect(current_x, 0, block_width, self.height()))
            current_x += block_width + self.spacing
        return rects

    def _swatch_index_at(self, pos) -> int:
        for i, rect in enumerate(self._compute_swatch_rects()):
            if rect.contains(pos):
                return i
        return -1

    def _build_accessible_description(self) -> str:
        hint = "使用左右方向键、Home 或 End 切换色块，按 Enter 或 Space 复制当前颜色 Hex 代码"
        if not self.color_data:
            return f"暂无颜色数据；{hint}"
        summary = "、".join(
            f"{item['hex']} ({item['proportion'] * 100:.1f}%)"
            for item in self.color_data
        )
        return f"包含 {len(self.color_data)} 种颜色: {summary}；{hint}"

    def _update_accessibility(self, active_index: int = -1) -> None:
        description = self._build_accessible_description()
        if 0 <= active_index < len(self.color_data):
            color = self.color_data[active_index]
            pct = color['proportion'] * 100
            apply_accessible_metadata(
                self,
                f"色条第 {active_index + 1}/{len(self.color_data)} 项：{color['hex']}，占比 {pct:.1f}%",
                description,
            )
            self.setToolTip(f"{color['hex']} ({pct:.1f}%)")
        else:
            apply_accessible_metadata(
                self,
                f"配色色条，共 {len(self.color_data)} 种颜色",
                description,
            )
            self.setToolTip("")

    def _ensure_swatch_visible(self, index: int) -> None:
        rects = self._compute_swatch_rects()
        if not (0 <= index < len(rects)):
            return
        ancestor = self.parentWidget()
        while ancestor is not None:
            if isinstance(ancestor, QScrollArea) and ancestor.widget() is not None:
                center = self.mapTo(ancestor.widget(), rects[index].center())
                ancestor.ensureVisible(center.x(), center.y(), self.MIN_SWATCH_WIDTH, 10)
                return
            ancestor = ancestor.parentWidget()

    def _set_focused_index(self, index: int) -> None:
        if not self.color_data:
            self.focused_index = -1
            self._update_accessibility(-1)
            self.update()
            return
        clamped = max(0, min(index, len(self.color_data) - 1))
        self.focused_index = clamped
        self._update_accessibility(clamped)
        self._ensure_swatch_visible(clamped)
        self.update()

    def _copy_color_at(self, index: int) -> None:
        if 0 <= index < len(self.color_data):
            color = self.color_data[index]
            QApplication.clipboard().setText(color['hex'])
            InfoBar.success(
                "已复制",
                f"Hex 代码 {color['hex']} 已复制到剪贴板",
                duration=1500,
                parent=self.window(),
            )

    @staticmethod
    def _draw_two_tone_outline(painter: QPainter, rect: QRect, hex_color: str) -> None:
        """绘制自适应双色高对比度边框，确保任意底色 >= 3.0:1。"""
        primary_hex, secondary_hex = adaptive_outline_colors(hex_color)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if rect.width() >= 6 and rect.height() >= 6:
            painter.setPen(QPen(QColor(secondary_hex), 2))
            painter.drawRect(rect.adjusted(1, 1, -1, -1))
            painter.setPen(QPen(QColor(primary_hex), 2))
            painter.drawRect(rect.adjusted(3, 3, -3, -3))
        else:
            painter.setPen(QPen(QColor(primary_hex), 2))
            painter.drawRect(rect.adjusted(1, 1, -1, -1))
        painter.setPen(Qt.PenStyle.NoPen)

    def paintEvent(self, event):
        if not self.color_data:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)

        rects = self._compute_swatch_rects()
        has_focus = self.hasFocus()
        for i, (data, rect) in enumerate(zip(self.color_data, rects)):
            color = QColor(data['hex'])
            painter.setBrush(QBrush(color))
            painter.drawRect(rect)

            if i == self.hovered_index or (has_focus and i == self.focused_index):
                self._draw_two_tone_outline(painter, rect, data['hex'])

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if self.color_data:
            target = self.focused_index if 0 <= self.focused_index < len(self.color_data) else 0
            self._set_focused_index(target)
        else:
            self._update_accessibility(-1)
            self.update()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.focused_index = -1
        if self.hovered_index != -1:
            self._update_accessibility(self.hovered_index)
        else:
            self._update_accessibility(-1)
        self.update()

    def keyPressEvent(self, event):
        if not self.color_data:
            super().keyPressEvent(event)
            return

        key = event.key()
        current = self.focused_index if 0 <= self.focused_index < len(self.color_data) else 0

        if key == Qt.Key.Key_Left:
            self._set_focused_index(current - 1)
            event.accept()
            return
        if key == Qt.Key.Key_Right:
            self._set_focused_index(current + 1)
            event.accept()
            return
        if key == Qt.Key.Key_Home:
            self._set_focused_index(0)
            event.accept()
            return
        if key == Qt.Key.Key_End:
            self._set_focused_index(len(self.color_data) - 1)
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if not event.isAutoRepeat():
                self._copy_color_at(current)
            event.accept()
            return

        super().keyPressEvent(event)

    def mouseMoveEvent(self, event):
        if not self.color_data:
            return

        new_hover_index = self._swatch_index_at(event.pos())
        if new_hover_index != self.hovered_index:
            self.hovered_index = new_hover_index
            self.update()

            if new_hover_index != -1:
                color = self.color_data[new_hover_index]
                self.setToolTip(f"{color['hex']} ({color['proportion']*100:.1f}%)")
            elif self.hasFocus() and 0 <= self.focused_index < len(self.color_data):
                self._update_accessibility(self.focused_index)
            else:
                self.setToolTip("")

    def leaveEvent(self, event):
        self.hovered_index = -1
        if self.hasFocus() and 0 <= self.focused_index < len(self.color_data):
            self._update_accessibility(self.focused_index)
        else:
            self.setToolTip("")
        self.update()

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if event.button() != Qt.MouseButton.LeftButton or not self.color_data:
            return
        idx = self._swatch_index_at(event.pos())
        if idx == -1:
            idx = self.hovered_index
        if 0 <= idx < len(self.color_data):
            self._set_focused_index(idx)
            self._copy_color_at(idx)

    def export_to_image(self, filepath, width=1200, height=80):
        """将色条导出为图片"""
        if not self.color_data:
            return False

        image = QImage(width, height, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)

        # 计算可用总宽度
        total_spacing = (len(self.color_data) - 1) * self.spacing
        available_width = width - total_spacing
        
        current_x = 0
        for i, data in enumerate(self.color_data):
            # 计算当前色块宽度
            if i == len(self.color_data) - 1:
                block_width = width - current_x
            else:
                block_width = max(1, int(available_width * data['proportion']))
            
            # 绘制色块
            rect = QRect(current_x, 0, block_width, height)
            color = QColor(data['hex'])
            painter.setBrush(QBrush(color))
            painter.drawRect(rect)
            
            current_x += block_width + self.spacing
            
        painter.end()
        return image.save(filepath)
