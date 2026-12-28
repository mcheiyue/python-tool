from PyQt6.QtWidgets import QWidget, QApplication
from PyQt6.QtGui import QPainter, QColor, QBrush, QPen, QImage
from PyQt6.QtCore import Qt, QRect
from qfluentwidgets import InfoBar

from ui.accessibility import apply_accessible_metadata
from ui.design_system import adaptive_outline_colors

class ColorBar(QWidget):
    def __init__(self, color_data=None, parent=None):
        super().__init__(parent)
        self.setFixedHeight(50)
        self.color_data = color_data or []
        self.spacing = 2  # 色块间距
        self.setMouseTracking(True)
        self.hovered_index = -1
        self._sync_accessible_metadata()

    def _sync_accessible_metadata(self):
        if not self.color_data:
            apply_accessible_metadata(self, "主色调比例色条", "暂无颜色数据")
            return
        summary = "、".join(
            f"{item['hex']} ({item['proportion'] * 100:.1f}%)"
            for item in self.color_data
        )
        apply_accessible_metadata(
            self,
            "主色调比例色条",
            f"包含 {len(self.color_data)} 种颜色: {summary}；点击色块复制 Hex 代码",
        )

    def set_colors(self, color_data):
        self.color_data = color_data or []
        self._sync_accessible_metadata()
        self.update()

    def paintEvent(self, event):
        if not self.color_data:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)

        # 计算可用总宽度
        total_spacing = (len(self.color_data) - 1) * self.spacing
        available_width = self.width() - total_spacing
        
        current_x = 0
        for i, data in enumerate(self.color_data):
            # 计算当前色块宽度
            # 最后一个色块占用剩余空间，避免精度问题导致的空隙
            if i == len(self.color_data) - 1:
                block_width = self.width() - current_x
            else:
                block_width = max(1, int(available_width * data['proportion']))
            
            # 绘制色块
            rect = QRect(current_x, 0, block_width, self.height())
            color = QColor(data['hex'])
            painter.setBrush(QBrush(color))
            painter.drawRect(rect)
            
            # 绘制 hover 效果 (自适应双环高对比度边框，确保任意底色 >= 3.0:1)
            if i == self.hovered_index:
                primary_hex, secondary_hex = adaptive_outline_colors(data['hex'])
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
            
            current_x += block_width + self.spacing

    def mouseMoveEvent(self, event):
        # 计算当前鼠标下的色块索引
        if not self.color_data:
            return

        total_spacing = (len(self.color_data) - 1) * self.spacing
        available_width = self.width() - total_spacing
        
        current_x = 0
        new_hover_index = -1
        
        for i, data in enumerate(self.color_data):
            if i == len(self.color_data) - 1:
                block_width = self.width() - current_x
            else:
                block_width = max(1, int(available_width * data['proportion']))
            
            rect = QRect(current_x, 0, block_width, self.height())
            
            if rect.contains(event.pos()):
                new_hover_index = i
                break
            
            current_x += block_width + self.spacing
            
        if new_hover_index != self.hovered_index:
            self.hovered_index = new_hover_index
            self.update()
            
            if new_hover_index != -1:
                color = self.color_data[new_hover_index]
                self.setToolTip(f"{color['hex']} ({color['proportion']*100:.1f}%)")
            else:
                self.setToolTip("")

    def leaveEvent(self, event):
        self.hovered_index = -1
        self.update()

    def mousePressEvent(self, event):
        if self.hovered_index != -1:
            color = self.color_data[self.hovered_index]
            QApplication.clipboard().setText(color['hex'])
            InfoBar.success("已复制", f"Hex 代码 {color['hex']} 已复制到剪贴板", duration=1500, parent=self.window())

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
