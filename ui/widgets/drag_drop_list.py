import os
from PyQt6 import sip
from PyQt6.QtWidgets import (
    QWidget,
    QHBoxLayout,
    QListWidget,
    QAbstractItemView,
    QListWidgetItem,
)
from PyQt6.QtGui import (
    QAction,
    QKeySequence,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QPainter,
    QColor,
)
from PyQt6.QtCore import pyqtSignal, Qt, QEvent, QItemSelectionModel
from qfluentwidgets import ToolButton, FluentIcon as FIF

from ui.accessibility import apply_accessible_metadata
from ui.design_system import Colors, Spacing, bind_theme_change


class ListReorderToolbar(QWidget):
    """共享单指针排序工具栏（上移、下移、移除），用于替代纯拖拽排序。"""

    def __init__(self, list_widget: "DragDropListWidget", parent=None):
        super().__init__(parent)
        self._list_widget = list_widget

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.up_btn = ToolButton(FIF.UP, self)
        self.up_btn.setToolTip("上移选中项 (Ctrl+Up)")
        apply_accessible_metadata(
            self.up_btn,
            "上移选中项",
            "将当前选中的文件向上移动一位 (Ctrl+Up)",
        )
        self.up_btn.clicked.connect(list_widget.move_up)

        self.down_btn = ToolButton(FIF.DOWN, self)
        self.down_btn.setToolTip("下移选中项 (Ctrl+Down)")
        apply_accessible_metadata(
            self.down_btn,
            "下移选中项",
            "将当前选中的文件向下移动一位 (Ctrl+Down)",
        )
        self.down_btn.clicked.connect(list_widget.move_down)

        self.remove_btn = ToolButton(FIF.REMOVE, self)
        self.remove_btn.setToolTip("移除选中项 (Delete)")
        apply_accessible_metadata(
            self.remove_btn,
            "移除选中项",
            "从列表中移除当前选中的文件 (Delete)",
        )
        self.remove_btn.clicked.connect(list_widget.remove_selected)

        layout.addWidget(self.up_btn)
        layout.addSpacing(Spacing.XS)
        layout.addWidget(self.down_btn)
        layout.addSpacing(Spacing.MD)
        layout.addWidget(self.remove_btn)

        self.update_button_states(
            can_move_up=False,
            can_move_down=False,
            can_remove=False,
        )

    def update_button_states(
        self,
        *,
        can_move_up: bool,
        can_move_down: bool,
        can_remove: bool,
    ) -> None:
        """根据列表选中状态、边界位置与启用状态同步按钮可用性。"""
        self.up_btn.setEnabled(can_move_up)
        self.down_btn.setEnabled(can_move_down)
        self.remove_btn.setEnabled(can_remove)


class DragDropListWidget(QListWidget):
    files_dropped = pyqtSignal(list)
    list_changed = pyqtSignal()

    def __init__(
        self,
        parent=None,
        placeholder_text="拖拽文件到此处，或点击添加按钮",
        *,
        enable_reorder: bool = False,
    ):
        super().__init__(parent)
        self.placeholder_text = placeholder_text
        self._paths = set()
        self._reorder_enabled = bool(enable_reorder)
        self._reorder_toolbar: ListReorderToolbar | None = None
        self.up_action: QAction | None = None
        self.down_action: QAction | None = None
        self.remove_action: QAction | None = None

        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setFont(QFont("Microsoft YaHei UI", 10))
        apply_accessible_metadata(self, "文件列表", self.placeholder_text)

        # 应用初始样式并监听主题变化（销毁时自动断开）
        bind_theme_change(self, self.updateStyleSheet)

        if self._reorder_enabled:
            self._init_reorder_shortcuts()
            self._reorder_toolbar = ListReorderToolbar(self, parent)

        self.itemSelectionChanged.connect(self._update_reorder_controls)
        self.currentRowChanged.connect(self._update_reorder_controls)
        self.list_changed.connect(self._update_reorder_controls)
        self._update_reorder_controls()

    def _init_reorder_shortcuts(self) -> None:
        """绑定作用域限定在组件内的键盘排序与移除快捷键。"""
        self.up_action = QAction("上移选中项", self)
        self.up_action.setShortcut(QKeySequence("Ctrl+Up"))
        self.up_action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.up_action.triggered.connect(self.move_up)
        self.addAction(self.up_action)

        self.down_action = QAction("下移选中项", self)
        self.down_action.setShortcut(QKeySequence("Ctrl+Down"))
        self.down_action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.down_action.triggered.connect(self.move_down)
        self.addAction(self.down_action)

        self.remove_action = QAction("移除选中项", self)
        self.remove_action.setShortcut(QKeySequence("Delete"))
        self.remove_action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.remove_action.triggered.connect(self.remove_selected)
        self.addAction(self.remove_action)

    @property
    def reorder_toolbar(self) -> ListReorderToolbar | None:
        """返回可选的单指针排序工具栏（仅在 enable_reorder=True 或手动创建后非空）。"""
        if self._reorder_toolbar is not None and sip.isdeleted(self._reorder_toolbar):
            self._reorder_toolbar = None
        return self._reorder_toolbar

    def create_reorder_toolbar(self, parent=None) -> ListReorderToolbar:
        """获取或创建单指针排序工具栏，并同步当前按钮状态。"""
        toolbar = self.reorder_toolbar
        if toolbar is None:
            toolbar = ListReorderToolbar(self, parent)
            self._reorder_toolbar = toolbar
        elif parent is not None and toolbar.parent() is not parent:
            toolbar.setParent(parent)
        self._update_reorder_controls()
        return toolbar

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
        """根据当前主题更新样式（含 WCAG 2.2 焦点可见边框，对比度 >= 3:1）"""
        text_color = Colors.text_primary()
        hover_bg = Colors.surface_hover()
        border_color = Colors.border()
        focus_color = Colors.focus_ring()
        selected_bg = Colors.selection_bg()
        selected_color = Colors.selection_text()

        self.setStyleSheet(f"""
            QListWidget {{
                border: 1px solid {border_color};
                padding: 1px;
                border-radius: 8px;
                background-color: transparent;
                outline: 0;
            }}
            QListWidget:focus {{
                border: 2px solid {focus_color};
                padding: 0px;
            }}
            QListWidget::item {{
                height: 36px;
                padding-left: 10px;
                margin: 2px 4px;
                border: 2px solid transparent;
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
            QListWidget::item:focus {{
                border: 2px solid {focus_color};
            }}
            QListWidget::item:selected:focus {{
                background-color: {selected_bg};
                color: {selected_color};
                border: 2px solid {focus_color};
            }}
        """)
        self.viewport().update()

    def changeEvent(self, event):
        """响应启用/禁用状态变化，联动更新排序工具栏与快捷键可用性。"""
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange:
            self._update_reorder_controls()

    def _target_rows(self) -> list[int]:
        """返回当前待操作的行索引（优先选中项，回退到 currentRow）。"""
        selected = sorted({idx.row() for idx in self.selectedIndexes() if 0 <= idx.row() < self.count()})
        if selected:
            return selected
        current = self.currentRow()
        if 0 <= current < self.count():
            return [current]
        return []

    def _update_reorder_controls(self, *_args) -> None:
        """根据启用状态、选中行与边界位置刷新排序按钮和快捷键状态。"""
        enabled = self.isEnabled()
        rows = self._target_rows() if enabled else []
        count = self.count()
        has_selection = bool(rows)
        can_move_up = has_selection and rows != list(range(len(rows)))
        can_move_down = has_selection and rows != list(range(count - len(rows), count))

        for action, action_enabled in (
            (self.up_action, enabled),
            (self.down_action, enabled),
            (self.remove_action, enabled),
        ):
            if action is not None:
                action.setEnabled(action_enabled)

        toolbar = self.reorder_toolbar
        if toolbar is not None:
            toolbar.update_button_states(
                can_move_up=can_move_up,
                can_move_down=can_move_down,
                can_remove=has_selection,
            )

    def _restore_selection(self, rows: list[int], current_row: int, had_focus: bool) -> None:
        """在排序或移除后恢复选中项、当前行及键盘焦点。"""
        selection_model = self.selectionModel()
        if selection_model is not None:
            selection_model.clearSelection()
        if 0 <= current_row < self.count():
            self.setCurrentRow(
                current_row,
                QItemSelectionModel.SelectionFlag.Current,
            )
        for row in rows:
            item = self.item(row)
            if item is not None:
                item.setSelected(True)
        if had_focus and self.isEnabled():
            self.setFocus(Qt.FocusReason.OtherFocusReason)

    def move_up(self) -> bool:
        """将当前或选中的列表项上移一位，保持焦点与选中态。"""
        if not self.isEnabled():
            return False
        rows = self._target_rows()
        if not rows or rows == list(range(len(rows))):
            return False

        had_focus = self.hasFocus()
        current_row = self.currentRow()
        new_rows: list[int] = []
        moved_current = current_row
        moved_any = False

        for row in rows:
            if row > 0 and (row - 1) not in new_rows:
                item = self.takeItem(row)
                self.insertItem(row - 1, item)
                new_rows.append(row - 1)
                if row == current_row:
                    moved_current = row - 1
                moved_any = True
            else:
                new_rows.append(row)

        if not moved_any:
            return False

        target_current = moved_current if 0 <= moved_current < self.count() else new_rows[0]
        self._restore_selection(new_rows, target_current, had_focus)
        self.list_changed.emit()
        return True

    def move_down(self) -> bool:
        """将当前或选中的列表项下移一位，保持焦点与选中态。"""
        if not self.isEnabled():
            return False
        rows = self._target_rows()
        count = self.count()
        if not rows or rows == list(range(count - len(rows), count)):
            return False

        had_focus = self.hasFocus()
        current_row = self.currentRow()
        new_rows_rev: list[int] = []
        moved_current = current_row
        moved_any = False

        for row in reversed(rows):
            if row < count - 1 and (row + 1) not in new_rows_rev:
                item = self.takeItem(row)
                self.insertItem(row + 1, item)
                new_rows_rev.append(row + 1)
                if row == current_row:
                    moved_current = row + 1
                moved_any = True
            else:
                new_rows_rev.append(row)

        if not moved_any:
            return False

        new_rows = sorted(new_rows_rev)
        target_current = moved_current if 0 <= moved_current < self.count() else new_rows[-1]
        self._restore_selection(new_rows, target_current, had_focus)
        self.list_changed.emit()
        return True

    def remove_selected(self) -> bool:
        """移除当前或选中的列表项，同步内部路径集合并发出 list_changed。"""
        if not self.isEnabled():
            return False
        rows = self._target_rows()
        if not rows:
            return False

        had_focus = self.hasFocus()
        first_row = rows[0]
        for row in reversed(rows):
            self.takeItem(row)

        if self.count() > 0:
            next_row = min(first_row, self.count() - 1)
            self._restore_selection([next_row], next_row, had_focus)
        elif had_focus and self.isEnabled():
            self.setFocus(Qt.FocusReason.OtherFocusReason)

        self.list_changed.emit()
        return True

    def dragEnterEvent(self, event: QDragEnterEvent):
        if not self.isEnabled():
            event.ignore()
            return
        if event.mimeData().hasUrls():
            event.accept()
        elif event.source() == self:
            event.accept()
            super().dragEnterEvent(event)
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if not self.isEnabled():
            event.ignore()
            return
        if event.mimeData().hasUrls():
            event.accept()
        elif event.source() == self:
            event.accept()
            super().dragMoveEvent(event)
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent):
        if not self.isEnabled():
            event.ignore()
            return
        if event.mimeData().hasUrls():
            files = []
            for url in event.mimeData().urls():
                path = url.toLocalFile()
                if os.path.isfile(path): files.append(path)
            if files: self.files_dropped.emit(files)
        elif event.source() == self:
            super().dropEvent(event)
            self._sync_paths()
            self.list_changed.emit()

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
        had_items = self.count() > 0 or bool(self._paths)
        self._paths.clear()
        super().clear()
        if had_items:
            self.list_changed.emit()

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
        if added > 0:
            self.list_changed.emit()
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
