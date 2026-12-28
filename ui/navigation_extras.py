from PyQt6.QtCore import QEvent, QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import QApplication, QWidget
from qfluentwidgets import SearchLineEdit, NavigationDisplayMode

from core.utils.resource_path import get_resource_path
from ui.widgets.search_popup import SearchResultPopup


def focus_interface_widget(widget) -> None:
    """安全将键盘焦点转移到目标页面（兼容 UILazyLoader 与普通控件/测试桩）。"""
    if widget is None:
        return
    if hasattr(widget, "focus_target"):
        widget.focus_target()
        return
    if isinstance(widget, QWidget):
        if widget.focusPolicy() == Qt.FocusPolicy.NoFocus:
            widget.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        widget.setFocus(Qt.FocusReason.OtherFocusReason)
    elif hasattr(widget, "setFocus"):
        widget.setFocus()


class NavigationSearchLineEdit(SearchLineEdit):
    """支持在导航栏中使用的搜索框"""
    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        # 搜索框不需要被选中样式，但需要满足接口要求

    def setSelected(self, isSelected):
        # 必须实现此方法以满足 NavigationInterface 接口
        pass


def refresh_navigation_icons(window):
    """主题切换后按 icon_mapping 刷新导航图标（公开 API：panel.widget(routeKey)）"""
    panel = window.navigationInterface.panel
    for object_name, icon_path in window.icon_mapping.items():
        try:
            item = panel.widget(object_name)
        except Exception:
            continue
        if hasattr(item, 'setIcon'):
            item.setIcon(window.get_icon(icon_path))
    window.navigationInterface.update()
    window.navigationInterface.repaint()


class SearchController(QObject):
    """Ctrl+K 搜索控制器：弹窗、模糊匹配与页面跳转（从 MainWindow 拆出）"""

    def __init__(self, window, search_box):
        super().__init__(window if isinstance(window, QObject) else None)
        self.window = window
        self.search_box = search_box
        popup_parent = window if isinstance(window, QWidget) else None
        self.search_popup = SearchResultPopup(popup_parent)
        self.search_popup.itemClicked.connect(self.on_result_clicked)
        search_box.textChanged.connect(self.on_text_changed)
        search_box.returnPressed.connect(self.on_return_pressed)
        search_box.installEventFilter(self)

    @staticmethod
    def _is_descendant_of(widget, ancestor) -> bool:
        if widget is None or ancestor is None:
            return False
        if widget is ancestor:
            return True
        if isinstance(ancestor, QWidget) and isinstance(widget, QWidget):
            return ancestor.isAncestorOf(widget)
        return False

    def eventFilter(self, obj, event):
        if obj is self.search_box:
            event_type = event.type()
            if event_type == QEvent.Type.KeyPress:
                key = event.key()
                if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                    if self.search_popup.isVisible() and self.search_popup.count() > 0:
                        count = self.search_popup.count()
                        current = self.search_popup.currentRow()
                        if key == Qt.Key.Key_Down:
                            next_row = 0 if current < 0 else (current + 1) % count
                        else:
                            next_row = count - 1 if current <= 0 else current - 1
                        self.search_popup.setCurrentRow(next_row)
                        item = self.search_popup.item(next_row)
                        if item is not None:
                            self.search_popup.scrollToItem(item)
                        return True
                elif key == Qt.Key.Key_Escape:
                    if self.search_popup.isVisible():
                        self.search_popup.hide()
                        self.search_box.setFocus()
                        return True
            elif event_type == QEvent.Type.FocusOut:
                if self.search_popup.isVisible():
                    focus_widget = QApplication.focusWidget()
                    active_window = QApplication.activeWindow()
                    in_search = self._is_descendant_of(focus_widget, self.search_box)
                    in_popup = (
                        self._is_descendant_of(focus_widget, self.search_popup)
                        or active_window is self.search_popup
                    )
                    if not in_search and not in_popup and not self.search_popup.underMouse():
                        self.search_popup.hide()
        return super().eventFilter(obj, event)

    def activate(self):
        """激活搜索框 (Ctrl+K)"""
        # NavigationInterface 无 isExpanded；展开态由 panel.displayMode 表达
        if self.window.navigationInterface.panel.displayMode not in (
            NavigationDisplayMode.EXPAND, NavigationDisplayMode.MENU
        ):
            self.window.navigationInterface.expand()

        self.search_box.setFocus()
        self.search_box.selectAll()

    def on_text_changed(self, text):
        """搜索文本变化处理"""
        if not text:
            self.search_popup.hide()
            return

        # 执行模糊搜索
        results = self.window.search_engine.search(text)

        if results:
            # 准备图标
            icons = {}
            for res in results:
                icon_file = self.window.icon_name_map.get(res.name, "magic.svg")
                icons[res.name] = self.window.get_icon(get_resource_path(f"assets/icons/{icon_file}"))

            # 使用全局坐标将工具窗口定位在搜索框正下方
            pos = self.search_box.mapToGlobal(self.search_box.rect().bottomLeft())

            self.search_popup.move(pos.x(), pos.y() + 5)
            self.search_popup.show_results(results, icons, self.search_box.width())
        else:
            self.search_popup.hide()

    def on_return_pressed(self):
        """回车键处理"""
        if self.search_popup.isVisible() and self.search_popup.count() > 0:
            item = self.search_popup.currentItem() or self.search_popup.item(0)
            if item is not None:
                feature_name = item.data(Qt.ItemDataRole.UserRole)
                self.on_result_clicked(feature_name)

    def on_clicked(self):
        # 搜索框点击时不进行页面切换，仅保持焦点
        self.search_box.setFocus()
        if self.search_box.text():
            self.on_text_changed(self.search_box.text())

    def on_result_clicked(self, feature_name):
        """搜索结果点击处理"""
        if feature_name in self.window.interfaces:
            target = self.window.interfaces[feature_name]
            self.window.switchTo(target)
            # 清空搜索框并隐藏弹窗
            self.search_box.clear()
            self.search_popup.hide()
            # 在收起侧边栏前先将焦点安全转移到目标页面（兼容 UILazyLoader）
            focus_interface_widget(target)
            # 自动收起侧边栏（使用 panel.collapse() 方法）
            self.window.navigationInterface.panel.collapse()
