"""Ctrl+K 搜索激活、键盘导航与焦点管理回归测试。

历史 bug：
1. SearchController.activate 访问不存在的 NavigationInterface.isExpanded，
   按 Ctrl+K 必抛 AttributeError，被 CrashHandler 吞掉后功能静默失效。
2. SearchResultPopup 使用 Qt.WindowType.Popup 导致输入时抢占焦点、样式含 outline: none，
   且缺少方向键导航、Esc 恢复焦点及侧边栏折叠前焦点转移逻辑。

这里用轻量桩与最小 Qt 窗口锁定控制器契约（不构造完整 MainWindow——全量测试序列中
QConfig 会提前析构，属既有问题）；真实窗口的集成验证见 .omo/smoke_visual.py 的 SEARCH 段。
"""
import sys
import types
from types import SimpleNamespace

from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PyQt6.QtGui import QIcon, QKeyEvent
from PyQt6.QtWidgets import QApplication, QPushButton, QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import NavigationDisplayMode, Theme, setTheme

from core.utils.fuzzy_search import SearchResult
from core.utils.lazy_loader import UILazyLoader
from ui.design_system import Colors
from ui.main_window import MainWindow
from ui.navigation_extras import NavigationSearchLineEdit, SearchController
from ui.widgets.search_popup import SearchResultPopup


class _PanelStub:
    def __init__(self, mode, on_collapse=None):
        self.displayMode = mode
        self.expanded = False
        self.collapsed = False
        self._on_collapse = on_collapse

    def expand(self):
        self.expanded = True

    def collapse(self):
        if self._on_collapse is not None:
            self._on_collapse()
        self.collapsed = True
        self.displayMode = NavigationDisplayMode.COMPACT


class _NavStub:
    def __init__(self, mode, on_collapse=None):
        self.panel = _PanelStub(mode, on_collapse=on_collapse)

    def expand(self):
        self.panel.expand()


class _BoxStub:
    def __init__(self):
        self.focused = False
        self.selected = False

    def setFocus(self):
        self.focused = True

    def selectAll(self):
        self.selected = True


class _SearchEngineStub:
    def __init__(self, results):
        self._results = results

    def search(self, _text):
        return list(self._results)


class _HostWindow(QWidget):
    """用于回归测试的最小真实 Qt 宿主窗口。"""

    def __init__(self, results, interfaces=None, on_collapse=None):
        super().__init__()
        self.setGeometry(120, 90, 640, 480)
        self.search_engine = _SearchEngineStub(results)
        self.icon_name_map = {}
        self.navigationInterface = _NavStub(NavigationDisplayMode.EXPAND, on_collapse=on_collapse)
        self.stackedWidget = QStackedWidget(self)
        self.interfaces = {}
        self.switched_to = []

        layout = QVBoxLayout(self)
        self.search_box = NavigationSearchLineEdit(self)
        self.search_box.setFixedWidth(220)
        self.other_btn = QPushButton("其他按钮", self)
        layout.addWidget(self.search_box)
        layout.addWidget(self.other_btn)
        layout.addWidget(self.stackedWidget)

        for name, widget in (interfaces or {}).items():
            self.stackedWidget.addWidget(widget)
            self.interfaces[name] = widget

        self.controller = SearchController(self, self.search_box)

    def get_icon(self, _path):
        return QIcon()

    def switchTo(self, widget):
        self.switched_to.append(widget)
        if self.stackedWidget.indexOf(widget) == -1:
            self.stackedWidget.addWidget(widget)
        self.stackedWidget.setCurrentWidget(widget)


def _sample_results():
    return [
        SearchResult(name="PDF 合并", description="将多个 PDF 文件合并为一个", score=100, match_type="exact"),
        SearchResult(name="PDF 拆分/提取", description="拆分或提取 PDF 页面", score=90, match_type="prefix"),
        SearchResult(name="PDF 压缩", description="压缩 PDF 文件大小", score=80, match_type="fuzzy"),
    ]


def _send_key(target, key):
    event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(target, event)
    QApplication.processEvents()


def _cleanup_widgets(*widgets):
    for widget in widgets:
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _activate(mode):
    nav = _NavStub(mode)
    box = _BoxStub()
    ctrl = SimpleNamespace(window=SimpleNamespace(navigationInterface=nav), search_box=box)
    SearchController.activate(ctrl)
    return nav, box


def test_activate_expands_collapsed_panel():
    nav, box = _activate(NavigationDisplayMode.MINIMAL)
    assert nav.panel.expanded is True
    assert (box.focused, box.selected) == (True, True)


def test_activate_keeps_expanded_panel():
    nav, box = _activate(NavigationDisplayMode.EXPAND)
    assert nav.panel.expanded is False
    assert box.focused is True


def test_search_popup_uses_non_activating_tool_flags_and_visible_focus_style(qapp):
    setTheme(Theme.LIGHT)
    QApplication.processEvents()
    popup = SearchResultPopup()
    try:
        flags = popup.windowFlags()
        assert popup.windowType() == Qt.WindowType.Tool
        assert flags & Qt.WindowType.FramelessWindowHint
        assert flags & Qt.WindowType.NoDropShadowWindowHint
        assert popup.windowType() != Qt.WindowType.Popup
        assert popup.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating) is True
        assert popup.focusPolicy() == Qt.FocusPolicy.NoFocus

        light_qss = popup.styleSheet()
        assert "outline: none" not in light_qss
        assert Colors.FOCUS_RING_LIGHT in light_qss

        setTheme(Theme.DARK)
        QApplication.processEvents()
        dark_qss = popup.styleSheet()
        assert "outline: none" not in dark_qss
        assert Colors.FOCUS_RING_DARK in dark_qss
    finally:
        _cleanup_widgets(popup)
        setTheme(Theme.LIGHT)
        QApplication.processEvents()


def test_search_popup_does_not_steal_focus_and_uses_global_coordinates(qapp):
    results = _sample_results()
    host = _HostWindow(results)
    try:
        host.show()
        host.search_box.setFocus()
        QApplication.processEvents()

        host.search_box.setText("PDF")
        QApplication.processEvents()

        popup = host.controller.search_popup
        assert popup.isVisible() is True
        assert popup.hasFocus() is False
        assert host.focusWidget() is host.search_box

        expected_pos = host.search_box.mapToGlobal(host.search_box.rect().bottomLeft()) + QPoint(0, 5)
        assert popup.pos() == expected_pos
    finally:
        host.controller.search_popup.hide()
        _cleanup_widgets(host)


def test_arrow_keys_navigate_results_and_return_activates_current_item(qapp):
    results = _sample_results()
    pages = {res.name: QWidget() for res in results}
    host = _HostWindow(results, interfaces=pages)
    try:
        host.show()
        host.search_box.setFocus()
        host.search_box.setText("PDF")
        QApplication.processEvents()

        popup = host.controller.search_popup
        assert popup.isVisible() is True
        assert popup.currentRow() == 0

        # Down: 0 -> 1 -> 2 -> wrap 0
        _send_key(host.search_box, Qt.Key.Key_Down)
        assert popup.currentRow() == 1
        _send_key(host.search_box, Qt.Key.Key_Down)
        assert popup.currentRow() == 2
        _send_key(host.search_box, Qt.Key.Key_Down)
        assert popup.currentRow() == 0

        # Up: 0 -> wrap 2 -> 1
        _send_key(host.search_box, Qt.Key.Key_Up)
        assert popup.currentRow() == 2
        _send_key(host.search_box, Qt.Key.Key_Up)
        assert popup.currentRow() == 1
        assert host.focusWidget() is host.search_box

        # Return activates currentItem() (row 1: "PDF 拆分/提取")
        host.controller.on_return_pressed()
        QApplication.processEvents()

        assert host.switched_to == [pages["PDF 拆分/提取"]]
        assert popup.isVisible() is False
        assert host.search_box.text() == ""
        assert host.navigationInterface.panel.collapsed is True
    finally:
        host.controller.search_popup.hide()
        _cleanup_widgets(host)


def test_return_falls_back_to_first_item_when_no_current_item(qapp):
    results = _sample_results()
    pages = {res.name: QWidget() for res in results}
    host = _HostWindow(results, interfaces=pages)
    try:
        host.show()
        host.search_box.setFocus()
        host.search_box.setText("PDF")
        QApplication.processEvents()

        popup = host.controller.search_popup
        popup.setCurrentRow(-1)
        assert popup.currentItem() is None

        host.controller.on_return_pressed()
        QApplication.processEvents()

        assert host.switched_to == [pages["PDF 合并"]]
    finally:
        host.controller.search_popup.hide()
        _cleanup_widgets(host)


def test_escape_closes_popup_and_restores_focus_to_search_box(qapp):
    results = _sample_results()
    host = _HostWindow(results)
    try:
        host.show()
        host.search_box.setFocus()
        host.search_box.setText("PDF")
        QApplication.processEvents()

        popup = host.controller.search_popup
        assert popup.isVisible() is True

        _send_key(host.search_box, Qt.Key.Key_Escape)

        assert popup.isVisible() is False
        assert host.focusWidget() is host.search_box
    finally:
        host.controller.search_popup.hide()
        _cleanup_widgets(host)


def test_focus_out_outside_search_and_popup_hides_popup(qapp):
    results = _sample_results()
    host = _HostWindow(results)
    try:
        host.show()
        host.search_box.setFocus()
        host.search_box.setText("PDF")
        QApplication.processEvents()

        popup = host.controller.search_popup
        assert popup.isVisible() is True

        # 将焦点移到弹窗与搜索框之外的控件，触发 FocusOut 隐藏弹窗
        host.activateWindow()
        host.search_box.setFocus()
        QApplication.processEvents()
        assert host.search_box.hasFocus() is True

        host.other_btn.setFocus()
        QApplication.processEvents()

        assert popup.isVisible() is False
    finally:
        host.controller.search_popup.hide()
        _cleanup_widgets(host)


def test_result_click_transfers_focus_before_panel_collapse(qapp):
    results = _sample_results()
    target_page = QWidget()
    focus_at_collapse = {}

    def _record_collapse():
        focus_at_collapse["focus_widget"] = host.focusWidget()
        focus_at_collapse["search_has_focus"] = host.search_box.hasFocus()

    host = _HostWindow(results, interfaces={"PDF 合并": target_page}, on_collapse=_record_collapse)
    try:
        host.show()
        host.search_box.setFocus()
        host.search_box.setText("PDF")
        QApplication.processEvents()

        host.controller.on_result_clicked("PDF 合并")
        QApplication.processEvents()

        assert host.navigationInterface.panel.collapsed is True
        assert focus_at_collapse["focus_widget"] is target_page
        assert focus_at_collapse["search_has_focus"] is False
        assert host.focusWidget() is target_page
    finally:
        host.controller.search_popup.hide()
        _cleanup_widgets(host)


def test_lazy_loader_receives_focus_and_transfers_to_real_interface(qapp, monkeypatch):
    class _DummyInterface(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.setObjectName("dummy_interface")

    fake_mod_name = "_test_dummy_lazy_interface_mod"
    fake_mod = types.ModuleType(fake_mod_name)
    fake_mod.DummyInterface = _DummyInterface
    monkeypatch.setitem(sys.modules, fake_mod_name, fake_mod)

    results = _sample_results()
    loader = UILazyLoader(fake_mod_name, "DummyInterface")
    focus_at_collapse = {}

    def _record_collapse():
        focus_at_collapse["focus_widget"] = host.focusWidget()

    host = _HostWindow(results, interfaces={"PDF 合并": loader}, on_collapse=_record_collapse)
    try:
        host.show()
        host.search_box.setFocus()
        host.search_box.setText("PDF")
        QApplication.processEvents()

        # 激活尚未加载完成的懒加载页面：折叠前焦点应先落在 loader 上
        host.controller.on_result_clicked("PDF 合并")
        assert focus_at_collapse["focus_widget"] is loader
        assert host.focusWidget() is loader

        # 完成延迟加载后，焦点自动转移到真实界面实例
        loader._load_target_interface()
        QApplication.processEvents()
        assert loader._is_loaded is True
        assert loader._real_interface is not None
        assert host.focusWidget() is loader._real_interface
    finally:
        host.controller.search_popup.hide()
        _cleanup_widgets(host)


def test_main_window_display_mode_changed_moves_focus_from_search_box(qapp):
    host = QWidget()
    layout = QVBoxLayout(host)
    search_box = NavigationSearchLineEdit(host)
    stacked = QStackedWidget(host)
    page = QWidget(host)
    stacked.addWidget(page)
    stacked.setCurrentWidget(page)
    layout.addWidget(search_box)
    layout.addWidget(stacked)

    popup = SearchResultPopup(host)
    stub = SimpleNamespace(
        search_box=search_box,
        stackedWidget=stacked,
        search_controller=SimpleNamespace(search_popup=popup),
    )
    try:
        host.show()
        search_box.setFocus()
        popup.show_results(_sample_results(), icons={}, parent_width=200)
        QApplication.processEvents()

        # 模拟面板折叠，search_box 原本持有焦点时应安全转移至当前页面
        host.activateWindow()
        search_box.setFocus()
        QApplication.processEvents()
        assert search_box.hasFocus() is True

        MainWindow.on_display_mode_changed(stub, NavigationDisplayMode.COMPACT)
        QApplication.processEvents()

        assert popup.isVisible() is False
        assert search_box.isVisible() is False
        assert search_box.hasFocus() is False
        assert host.focusWidget() is page
    finally:
        popup.hide()
        _cleanup_widgets(popup, host)


def test_search_on_text_changed_skips_unused_get_icon_calls(qapp):
    results = _sample_results()
    host = _HostWindow(results)
    get_icon_calls = []

    def _tracked_get_icon(path):
        get_icon_calls.append(path)
        return QIcon()

    host.get_icon = _tracked_get_icon
    try:
        host.show()
        for query in ("P", "PD", "PDF", "合并"):
            host.controller.on_text_changed(query)
            QApplication.processEvents()

        assert get_icon_calls == []
        assert host.controller.search_popup.isVisible() is True
        assert host.controller.search_popup.count() == len(results)
    finally:
        host.controller.search_popup.hide()
        _cleanup_widgets(host)


def test_search_popup_show_results_defaults_icons_to_none(qapp):
    results = _sample_results()
    popup = SearchResultPopup()
    try:
        popup.show_results(results, parent_width=260)
        QApplication.processEvents()
        assert popup.isVisible() is True
        assert popup.count() == len(results)

        popup.show_results(results, None, 260)
        QApplication.processEvents()
        assert popup.isVisible() is True
        assert popup.count() == len(results)
    finally:
        popup.hide()
        _cleanup_widgets(popup)


