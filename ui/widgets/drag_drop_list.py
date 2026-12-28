import os
from PyQt6.QtWidgets import QListWidget, QAbstractItemView
from PyQt6.QtGui import QDragEnterEvent, QDropEvent, QFont, QPainter, QColor
from PyQt6.QtCore import pyqtSignal, Qt

from ui.design_system import Colors, bind_theme_change

class DragDropListWidget(QListWidget):
    files_dropped = pyqtSignal(list)

    def __init__(self, parent=None, placeholder_text="拖拽文件到此处，或点击添加按钮"):
        super().__init__(parent)
        self.placeholder_text = placeholder_text
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setFont(QFont("Microsoft YaHei UI", 10))
        
        # 应用初始样式并监听主题变化（销毁时自动断开）
        bind_theme_change(self, self.updateStyleSheet)

    def setPlaceholderText(self, text):
        """设置占位文本"""
        self.placeholder_text = text
        self.update()

    def paintEvent(self, e):
        """重写绘制事件以显示占位文本"""
        super().paintEvent(e)
        
        if self.count() == 0:
            painter = QPainter(self.viewport())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            
            # 使用符合 WCAG 2.2 AA 对比度的语义辅助文本色
            color = QColor(Colors.text_muted())
                
            painter.setPen(color)
            font = self.font()
            font.setPointSize(12)
            painter.setFont(font)
            
            # 居中绘制文字
            rect = self.viewport().rect()
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.placeholder_text)

    def updateStyleSheet(self):
        """根据当前主题更新样式"""
        text_color = Colors.text_primary()
        hover_bg = Colors.surface_hover()
        border_color = Colors.border()
        focus_color = Colors.focus_ring()
        selected_bg = Colors.selection_bg()
        selected_color = Colors.selection_text()

        self.setStyleSheet(f"""
            QListWidget {{
                border: 1px solid {border_color};
                border-radius: 8px;
                background-color: transparent;
                outline: none;
            }}
            QListWidget:focus {{
                border: 1px solid {focus_color};
            }}
            QListWidget::item {{
                height: 36px;
                padding-left: 10px;
                margin: 2px 4px;
                border-radius: 4px;
                color: {text_color};
            }}
            QListWidget::item:hover {{
                background-color: {hover_bg};
            }}
            QListWidget::item:selected {{
                background-color: {selected_bg};
                color: {selected_color};
            }}
        """)
        self.viewport().update()

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.accept()
        elif event.source() == self:
            event.accept()
            super().dragEnterEvent(event)
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.accept()
        elif event.source() == self:
            event.accept()
            super().dragMoveEvent(event)
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent):
        if event.mimeData().hasUrls():
            files = []
            for url in event.mimeData().urls():
                path = url.toLocalFile()
                if os.path.isfile(path): files.append(path)
            if files: self.files_dropped.emit(files)
        elif event.source() == self:
            super().dropEvent(event)

    def add_files(self, files: list):
        """添加文件列表"""
        for path in files:
            if os.path.exists(path):
                # 检查是否已存在
                items = self.findItems(os.path.basename(path), Qt.MatchFlag.MatchExactly)
                if not items:
                    self.addItem(os.path.basename(path))
                    # 可以在 item data 中存储完整路径
                    self.item(self.count()-1).setData(Qt.ItemDataRole.UserRole, path)

    def get_files(self) -> list:
        """获取当前列表中的所有文件路径"""
        files = []
        for i in range(self.count()):
            item = self.item(i)
            path = item.data(Qt.ItemDataRole.UserRole)
            if path and os.path.exists(path):
                files.append(path)
        return files
