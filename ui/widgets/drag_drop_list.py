import os
from PyQt6.QtWidgets import QListWidget, QAbstractItemView, QListWidgetItem
from PyQt6.QtGui import QDragEnterEvent, QDropEvent, QFont, QPainter, QColor
from PyQt6.QtCore import pyqtSignal, Qt

from ui.accessibility import apply_accessible_metadata
from ui.design_system import Colors, bind_theme_change

class DragDropListWidget(QListWidget):
    files_dropped = pyqtSignal(list)

    def __init__(self, parent=None, placeholder_text="拖拽文件到此处，或点击添加按钮"):
        super().__init__(parent)
        self.placeholder_text = placeholder_text
        self._paths = set()
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setFont(QFont("Microsoft YaHei UI", 10))
        apply_accessible_metadata(self, "文件列表", self.placeholder_text)
        
        # 应用初始样式并监听主题变化（销毁时自动断开）
        bind_theme_change(self, self.updateStyleSheet)

    def setPlaceholderText(self, text):
        """设置占位文本"""
        self.placeholder_text = text or ""
        self.setAccessibleDescription(self.placeholder_text.strip())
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
            self._sync_paths()

    def _sync_paths(self):
        """从当前列表项重建内部路径集合，保持与显示项同步"""
        paths = set()
        for i in range(self.count()):
            item = self.item(i)
            if item is not None:
                path = item.data(Qt.ItemDataRole.UserRole)
                if path:
                    paths.add(path)
        self._paths = paths

    def clear(self):
        """清空列表及内部路径集合"""
        self._paths.clear()
        super().clear()

    def takeItem(self, row: int):
        """移除指定行项并同步从内部路径集合移除"""
        item = super().takeItem(row)
        if item is not None:
            path = item.data(Qt.ItemDataRole.UserRole)
            if path:
                self._paths.discard(path)
        return item

    def insertItem(self, row: int, item):
        """插入列表项并同步更新内部路径集合"""
        super().insertItem(row, item)
        if isinstance(item, QListWidgetItem):
            path = item.data(Qt.ItemDataRole.UserRole)
            if path:
                self._paths.add(path)

    def addItem(self, item):
        """追加列表项并同步更新内部路径集合"""
        super().addItem(item)
        if isinstance(item, QListWidgetItem):
            path = item.data(Qt.ItemDataRole.UserRole)
            if path:
                self._paths.add(path)

    def has_file(self, path: str) -> bool:
        """O(1) 检查路径是否已在列表中"""
        return path in self._paths

    def add_files(self, files: list, extensions=None, *, check_exists: bool = False) -> int:
        """添加文件列表，使用内部集合 O(1) 去重，返回实际新增数量"""
        allowed_exts = None
        if extensions is not None:
            allowed_exts = {
                ext.lower() if ext.startswith('.') else f'.{ext.lower()}'
                for ext in extensions
            }

        added = 0
        was_updates_enabled = self.updatesEnabled()
        batch_updates = len(files) > 1
        if batch_updates:
            self.setUpdatesEnabled(False)
        try:
            for path in files:
                if path in self._paths:
                    continue
                if check_exists and not os.path.exists(path):
                    continue
                if allowed_exts is not None:
                    ext = os.path.splitext(path)[1].lower()
                    if ext not in allowed_exts:
                        continue
                item = QListWidgetItem(os.path.basename(path))
                item.setData(Qt.ItemDataRole.UserRole, path)
                self._paths.add(path)
                super().addItem(item)
                added += 1
        finally:
            if batch_updates:
                self.setUpdatesEnabled(was_updates_enabled)
        return added

    def get_files(self, existing_only: bool = False) -> list:
        """获取当前列表中的所有文件路径（按显示顺序）"""
        files = []
        for i in range(self.count()):
            item = self.item(i)
            if item is None:
                continue
            path = item.data(Qt.ItemDataRole.UserRole)
            if path and (not existing_only or os.path.exists(path)):
                files.append(path)
        return files
