import os
from PyQt6.QtWidgets import QListWidget, QAbstractItemView, QListWidgetItem
from PyQt6.QtGui import QDragEnterEvent, QDropEvent, QFont, QPainter, QColor
from PyQt6.QtCore import pyqtSignal, Qt
from qfluentwidgets import isDarkTheme, qconfig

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
        
        # 应用初始样式
        self.updateStyleSheet()
        
        # 监听主题变化
        qconfig.themeChanged.connect(self.updateStyleSheet)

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
            
            # 设置文字颜色
            if isDarkTheme():
                color = QColor(255, 255, 255, 100)
            else:
                color = QColor(0, 0, 0, 100)
                
            painter.setPen(color)
            font = self.font()
            font.setPointSize(12)
            painter.setFont(font)
            
            # 居中绘制文字
            rect = self.viewport().rect()
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.placeholder_text)

    def updateStyleSheet(self):
        """根据当前主题更新样式"""
        is_dark = isDarkTheme()
        
        # 定义主题颜色
        if is_dark:
            text_color = "rgba(255, 255, 255, 0.9)"
            hover_bg = "rgba(255, 255, 255, 0.06)"
            border_color = "rgba(255, 255, 255, 0.12)"
            selected_bg = "rgba(118, 185, 237, 0.2)" # 稍微亮一点的蓝色背景
            selected_color = "#60cdff" # 亮蓝色
        else:
            text_color = "rgba(0, 0, 0, 0.8)"
            hover_bg = "rgba(0, 0, 0, 0.06)"
            border_color = "rgba(0, 0, 0, 0.12)"
            selected_bg = "rgba(0, 120, 212, 0.1)"
            selected_color = "#0078d4"

        self.setStyleSheet(f"""
            QListWidget {{
                border: 1px solid {border_color};
                border-radius: 8px;
                background-color: transparent;
                outline: none;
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
