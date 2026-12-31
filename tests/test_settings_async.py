from threading import Event, current_thread, main_thread
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QTimer
from qfluentwidgets import CaptionLabel

from core.external_tools.base import ExternalTool
import ui.interfaces.settings_interface as settings_module


def test_settings_detects_tools_off_main_thread(qtbot, monkeypatch):
    started, release = Event(), Event()

    class SlowTool(ExternalTool):
        name = "slow"
        display_name = "后台检测组件"

        def check_installed(self):
            assert current_thread() is not main_thread()
            started.set()
            release.wait(timeout=3)
            return False

        def get_path(self):
            return None

        def get_version(self):
            return None

    tool = SlowTool()
    manager = SimpleNamespace(get_all=lambda: [tool], get_status_all=lambda: [tool.get_status_info()])
    monkeypatch.setattr(settings_module, "AppContainer", lambda: SimpleNamespace(external_tool_manager=manager))
    monkeypatch.setattr(settings_module.SettingsInterface, "_manifest_entry", staticmethod(lambda name: None))
    page = None
    try:
        page = settings_module.SettingsInterface()
        qtbot.addWidget(page)
        assert started.wait(timeout=1)
        ticks = []
        QTimer.singleShot(0, lambda: ticks.append(True))
        qtbot.waitUntil(lambda: bool(ticks))
        labels = page.tools_layout.itemAt(0).widget().findChildren(CaptionLabel)
        assert any("检测" in label.text() for label in labels)
    finally:
        release.set()
        resolver = getattr(tool, "_resolver", None)
        if resolver is not None:
            assert resolver.wait(3000)
    assert page is not None
    qtbot.waitUntil(lambda: any("未安装" in label.text() for label in page.tools_layout.itemAt(0).widget().findChildren(CaptionLabel)))


def test_settings_notification_timing_persists_and_applies_immediately(qtbot, monkeypatch, tmp_path):
    """SettingsInterface 切换通知显示时长应立即写入 ConfigLoader 并对新通知生效。"""
    import config.loader as loader_mod
    import ui.widgets.notifications as notif

    monkeypatch.setattr(loader_mod, "get_data_root", lambda: tmp_path)
    loader_mod.ConfigLoader.clear_cache()

    manager = SimpleNamespace(get_all=lambda: [], get_status_all=lambda: [])
    monkeypatch.setattr(settings_module, "AppContainer", lambda: SimpleNamespace(external_tool_manager=manager))

    page = settings_module.SettingsInterface()
    qtbot.addWidget(page)

    assert page.notification_combo.currentIndex() == 0
    assert notif.get_notification_timing_mode() == notif.NOTIFICATION_TIMING_EXTENDED

    # 切换到 10 倍延长时长
    page.notification_combo.setCurrentIndex(1)
    assert notif.get_notification_timing_mode() == notif.NOTIFICATION_TIMING_10X
    assert notif.resolve_notification_duration(notif.DEFAULT_WARNING_DURATION_MS) == (
        notif.DEFAULT_WARNING_DURATION_MS * 10
    )

    # 切换到持久显示
    page.notification_combo.setCurrentIndex(2)
    assert notif.get_notification_timing_mode() == notif.NOTIFICATION_TIMING_PERSISTENT
    assert notif.resolve_notification_duration(notif.DEFAULT_SUCCESS_DURATION_MS) == -1

    # 重新打开设置页应回显已保存的偏好
    page2 = settings_module.SettingsInterface()
    qtbot.addWidget(page2)
    assert page2.notification_combo.currentIndex() == 2

    loader_mod.ConfigLoader.clear_cache()


def test_settings_async_refresh_preserves_and_falls_back_focus(qtbot, monkeypatch):
    """SettingsInterface 异步重建卡片时应保留匹配按钮焦点、按钮消失时回退首个可用按钮，且绝不抢占外部焦点。"""
    from PyQt6.QtWidgets import QAbstractButton, QApplication

    callbacks = {}

    class _ManualTool:
        def __init__(self, name, display_name, *, disabled=False):
            self.name = name
            self.display_name = display_name
            self.features = f"{display_name} 功能"
            self.download_url = "https://example.com"
            self.is_disabled = disabled

        def refresh_status_async(self, cb):
            callbacks.setdefault(self.name, []).append(cb)
            return None

        def clear_cache(self):
            pass

    tool = _ManualTool("pandoc", "Pandoc")

    def _disable(name):
        if name == tool.name:
            tool.is_disabled = True

    def _enable(name):
        if name == tool.name:
            tool.is_disabled = False

    manager = SimpleNamespace(
        get_all=lambda: [tool],
        get_tool=lambda n: tool if n == tool.name else None,
        disable_tool=_disable,
        enable_tool=_enable,
    )
    monkeypatch.setattr(settings_module, "AppContainer", lambda: SimpleNamespace(external_tool_manager=manager))
    monkeypatch.setattr(settings_module.SettingsInterface, "_manifest_entry", staticmethod(lambda name: {"version": "3.1"}))

    page = settings_module.SettingsInterface()
    qtbot.addWidget(page)
    page.show()
    QApplication.processEvents()

    def _find_btn(action_key):
        card = page._tool_cards["pandoc"]
        for btn in card.findChildren(QAbstractButton):
            if btn.property(page._TOOL_ACTION_KEY_PROP) == action_key:
                return btn
        return None

    # 1. 初始异步就绪（未安装）
    callbacks["pandoc"][-1]({
        "name": "pandoc",
        "display_name": "Pandoc",
        "features": tool.features,
        "download_url": tool.download_url,
        "installed": False,
        "disabled": False,
    })
    QApplication.processEvents()

    # 聚焦 refresh_btn 后触发 refresh_tools_ui，异步回调返回相同状态 -> 焦点恢复到新的 refresh_btn
    refresh_btn = _find_btn("refresh")
    assert refresh_btn is not None
    refresh_btn.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is refresh_btn

    page.refresh_tools_ui()
    QApplication.processEvents()
    callbacks["pandoc"][-1]({
        "name": "pandoc",
        "display_name": "Pandoc",
        "features": tool.features,
        "download_url": tool.download_url,
        "installed": False,
        "disabled": False,
    })
    QApplication.processEvents()
    new_refresh_btn = _find_btn("refresh")
    assert new_refresh_btn is not None
    assert new_refresh_btn is not refresh_btn
    assert QApplication.focusWidget() is new_refresh_btn

    # 2. 当异步刷新后已安装（refresh_btn 不再存在）-> 焦点回退到首个可用可聚焦按钮（uninstall）
    page.refresh_tools_ui()
    QApplication.processEvents()
    callbacks["pandoc"][-1]({
        "name": "pandoc",
        "display_name": "Pandoc",
        "features": tool.features,
        "download_url": tool.download_url,
        "installed": True,
        "disabled": False,
        "source": "portable",
    })
    QApplication.processEvents()
    uninstall_btn = _find_btn("uninstall")
    disable_btn = _find_btn("disable")
    assert uninstall_btn is not None and disable_btn is not None
    assert QApplication.focusWidget() is uninstall_btn

    # 3. 聚焦 disable_btn 并点击禁用 -> 禁用卡片同步重建时焦点回退到 enable_btn，后续异步回调仍保持在新的 enable_btn
    disable_btn.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is disable_btn

    page._disable_tool("pandoc")
    QApplication.processEvents()
    sync_enable_btn = _find_btn("enable")
    assert sync_enable_btn is not None
    assert QApplication.focusWidget() is sync_enable_btn

    callbacks["pandoc"][-1]({
        "name": "pandoc",
        "display_name": "Pandoc",
        "features": tool.features,
        "download_url": tool.download_url,
        "installed": False,
        "disabled": True,
    })
    QApplication.processEvents()
    async_enable_btn = _find_btn("enable")
    assert async_enable_btn is not None
    assert QApplication.focusWidget() is async_enable_btn

    # 4. 刷新期间用户主动将焦点移至其他区域（plugin_combo）-> 异步回调绝不抢占外部焦点
    page._enable_tool("pandoc")
    QApplication.processEvents()
    page.plugin_combo.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is page.plugin_combo

    callbacks["pandoc"][-1]({
        "name": "pandoc",
        "display_name": "Pandoc",
        "features": tool.features,
        "download_url": tool.download_url,
        "installed": True,
        "disabled": False,
        "source": "system",
    })
    QApplication.processEvents()
    assert QApplication.focusWidget() is page.plugin_combo


def test_settings_tool_card_buttons_have_disambiguating_accessible_names(qtbot, monkeypatch):
    """SettingsInterface 卡片中所有操作按钮的无障碍名称必须包含对应工具的 display_name 以区分不同工具。"""
    from PyQt6.QtWidgets import QAbstractButton

    manager = SimpleNamespace(get_all=lambda: [], get_tool=lambda n: None)
    monkeypatch.setattr(settings_module, "AppContainer", lambda: SimpleNamespace(external_tool_manager=manager))
    monkeypatch.setattr(settings_module.SettingsInterface, "_manifest_entry", staticmethod(lambda name: {"version": "1.0"}))

    page = settings_module.SettingsInterface()
    qtbot.addWidget(page)

    states = [
        {"name": "pandoc", "display_name": "Pandoc", "features": "", "download_url": "https://example.com", "installed": False, "disabled": True},
        {"name": "pandoc", "display_name": "Pandoc", "features": "", "download_url": "https://example.com", "installed": True, "disabled": False, "source": "portable"},
        {"name": "pandoc", "display_name": "Pandoc", "features": "", "download_url": "https://example.com", "installed": False, "disabled": False},
        {"name": "gs", "display_name": "Ghostscript", "features": "", "download_url": "https://example.com", "installed": False, "disabled": False},
    ]

    seen_keys = set()
    names_by_tool = {"Pandoc": set(), "Ghostscript": set()}
    for st in states:
        card = page._create_tool_card(st)
        qtbot.addWidget(card)
        buttons = card.findChildren(QAbstractButton)
        assert buttons
        for btn in buttons:
            key = btn.property(page._TOOL_ACTION_KEY_PROP)
            seen_keys.add(key)
            acc_name = btn.accessibleName()
            assert st["display_name"] in acc_name, f"{key} 缺少工具名: {acc_name!r}"
            names_by_tool[st["display_name"]].add(acc_name)

    assert {"enable", "uninstall", "disable", "open_libs", "download", "install", "refresh"}.issubset(seen_keys)
    assert names_by_tool["Pandoc"].isdisjoint(names_by_tool["Ghostscript"])


def test_settings_uninstall_runs_off_main_thread_and_refreshes_ui(qtbot, monkeypatch):
    """SettingsInterface._uninstall_tool 应在后台线程执行卸载，期间主线程保持响应且禁用卡片，完成后刷新 UI 并恢复焦点。"""
    from PyQt6.QtWidgets import QAbstractButton, QApplication
    import qfluentwidgets

    started, release = Event(), Event()
    uninstall_calls = []
    dialog_titles = []

    class _FakeMessageBox:
        def __init__(self, title, content, parent=None):
            dialog_titles.append(title)

        def exec(self):
            focus = QApplication.focusWidget()
            if focus is not None:
                focus.clearFocus()
            return True

    class _PortableTool:
        def __init__(self):
            self.name = "pandoc"
            self.display_name = "Pandoc"
            self.features = "Markdown 转 PDF"
            self.download_url = "https://example.com"
            self.is_disabled = False
            self.installed = True

        def refresh_status_async(self, cb):
            status = {
                "name": self.name,
                "display_name": self.display_name,
                "features": self.features,
                "download_url": self.download_url,
                "installed": self.installed and not self.is_disabled,
                "disabled": self.is_disabled,
                "source": "portable" if (self.installed and not self.is_disabled) else None,
            }
            QTimer.singleShot(0, lambda: cb(status))
            return None

        def clear_cache(self):
            pass

    tool = _PortableTool()

    def _uninstall(name):
        assert current_thread() is not main_thread()
        uninstall_calls.append(name)
        started.set()
        release.wait(timeout=5)
        tool.installed = False
        tool.is_disabled = True
        return True

    manager = SimpleNamespace(
        get_all=lambda: [tool],
        get_tool=lambda n: tool if n == tool.name else None,
        uninstall_tool=_uninstall,
    )
    monkeypatch.setattr(settings_module, "AppContainer", lambda: SimpleNamespace(external_tool_manager=manager))
    monkeypatch.setattr(settings_module.SettingsInterface, "_manifest_entry", staticmethod(lambda name: None))
    monkeypatch.setattr(qfluentwidgets, "MessageBox", _FakeMessageBox)

    page = settings_module.SettingsInterface()
    qtbot.addWidget(page)
    page.show()
    QApplication.processEvents()
    qtbot.waitUntil(
        lambda: any("便携版" in label.text() for label in page._tool_cards["pandoc"].findChildren(CaptionLabel)),
        timeout=3000,
    )

    def _find_btn(action_key):
        card = page._tool_cards["pandoc"]
        for btn in card.findChildren(QAbstractButton):
            if btn.property(page._TOOL_ACTION_KEY_PROP) == action_key:
                return btn
        return None

    uninstall_btn = _find_btn("uninstall")
    assert uninstall_btn is not None
    uninstall_btn.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is uninstall_btn

    try:
        page._uninstall_tool("pandoc")
        assert started.wait(timeout=2)

        # 卸载期间主线程事件循环必须保持响应
        ticks = []
        QTimer.singleShot(0, lambda: ticks.append(True))
        qtbot.waitUntil(lambda: bool(ticks), timeout=1000)

        # 卸载期间卡片应处于禁用状态
        assert page._tool_cards["pandoc"].isEnabled() is False
        assert len(page._uninstall_workers) == 1

        # 重复触发应被忽略（不重复弹窗、不重复启动 worker）
        page._uninstall_tool("pandoc")
        assert dialog_titles == ["确认卸载"]
        assert len(page._uninstall_workers) == 1
    finally:
        release.set()

    qtbot.waitUntil(lambda: len(page._uninstall_workers) == 0, timeout=3000)
    qtbot.waitUntil(
        lambda: any("已禁用" in label.text() for label in page._tool_cards["pandoc"].findChildren(CaptionLabel)),
        timeout=3000,
    )
    QApplication.processEvents()
    enable_btn = _find_btn("enable")
    assert enable_btn is not None
    assert QApplication.focusWidget() is enable_btn
    assert uninstall_calls == ["pandoc"]
    assert dialog_titles == ["确认卸载"]


def test_settings_uninstall_failure_reenables_card_and_shows_error(qtbot, monkeypatch):
    """后台卸载返回 False 时应重新启用卡片、弹出失败提示对话框并在关闭后恢复卸载按钮焦点。"""
    from PyQt6.QtWidgets import QAbstractButton, QApplication
    import qfluentwidgets

    started, release = Event(), Event()
    dialog_titles = []

    class _FakeMessageBox:
        def __init__(self, title, content, parent=None):
            dialog_titles.append(title)

        def exec(self):
            focus = QApplication.focusWidget()
            if focus is not None:
                focus.clearFocus()
            return True

    class _PortableTool:
        def __init__(self):
            self.name = "pandoc"
            self.display_name = "Pandoc"
            self.features = "Markdown 转 PDF"
            self.download_url = "https://example.com"
            self.is_disabled = False

        def refresh_status_async(self, cb):
            status = {
                "name": self.name,
                "display_name": self.display_name,
                "features": self.features,
                "download_url": self.download_url,
                "installed": True,
                "disabled": False,
                "source": "portable",
            }
            QTimer.singleShot(0, lambda: cb(status))
            return None

    tool = _PortableTool()

    def _uninstall_fail(name):
        assert current_thread() is not main_thread()
        started.set()
        release.wait(timeout=5)
        return False

    manager = SimpleNamespace(
        get_all=lambda: [tool],
        get_tool=lambda n: tool if n == tool.name else None,
        uninstall_tool=_uninstall_fail,
    )
    monkeypatch.setattr(settings_module, "AppContainer", lambda: SimpleNamespace(external_tool_manager=manager))
    monkeypatch.setattr(settings_module.SettingsInterface, "_manifest_entry", staticmethod(lambda name: None))
    monkeypatch.setattr(qfluentwidgets, "MessageBox", _FakeMessageBox)

    page = settings_module.SettingsInterface()
    qtbot.addWidget(page)
    page.show()
    QApplication.processEvents()
    qtbot.waitUntil(
        lambda: any("便携版" in label.text() for label in page._tool_cards["pandoc"].findChildren(CaptionLabel)),
        timeout=3000,
    )

    uninstall_btn = next(
        (
            btn
            for btn in page._tool_cards["pandoc"].findChildren(QAbstractButton)
            if btn.property(page._TOOL_ACTION_KEY_PROP) == "uninstall"
        ),
        None,
    )
    assert uninstall_btn is not None
    uninstall_btn.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is uninstall_btn

    try:
        page._uninstall_tool("pandoc")
        assert started.wait(timeout=2)
        assert page._tool_cards["pandoc"].isEnabled() is False
    finally:
        release.set()

    qtbot.waitUntil(lambda: len(page._uninstall_workers) == 0, timeout=3000)
    qtbot.waitUntil(lambda: page._tool_cards["pandoc"].isEnabled() is True, timeout=3000)
    QApplication.processEvents()
    assert QApplication.focusWidget() is uninstall_btn
    assert dialog_titles == ["确认卸载", "卸载失败"]


def test_settings_uninstall_safely_handles_deleted_page(qtbot, monkeypatch):
    """卸载过程中若设置页已被销毁，完成回调应安全退出且不抛出异常。"""
    from PyQt6 import sip
    from PyQt6.QtWidgets import QApplication
    import qfluentwidgets

    started, release = Event(), Event()

    class _FakeMessageBox:
        def __init__(self, title, content, parent=None):
            pass

        def exec(self):
            return True

    class _PortableTool:
        def __init__(self):
            self.name = "pandoc"
            self.display_name = "Pandoc"
            self.features = ""
            self.download_url = ""
            self.is_disabled = False

        def refresh_status_async(self, cb):
            return None

    tool = _PortableTool()

    def _uninstall(name):
        started.set()
        release.wait(timeout=5)
        return True

    manager = SimpleNamespace(
        get_all=lambda: [tool],
        get_tool=lambda n: tool if n == tool.name else None,
        uninstall_tool=_uninstall,
    )
    monkeypatch.setattr(settings_module, "AppContainer", lambda: SimpleNamespace(external_tool_manager=manager))
    monkeypatch.setattr(settings_module.SettingsInterface, "_manifest_entry", staticmethod(lambda name: None))
    monkeypatch.setattr(qfluentwidgets, "MessageBox", _FakeMessageBox)

    page = settings_module.SettingsInterface()
    page._uninstall_tool("pandoc")
    assert started.wait(timeout=2)
    worker = page._uninstall_workers[0]

    try:
        # 卸载仍在进行时销毁设置页
        sip.delete(page)
        assert sip.isdeleted(page)
    finally:
        release.set()
        assert worker.wait(3000)

    qtbot.waitUntil(lambda: getattr(tool, "_uninstall_worker", None) is None, timeout=3000)
    QApplication.processEvents()


@pytest.mark.parametrize("succeed", [True, False])
def test_settings_uninstall_does_not_steal_external_focus(qtbot, monkeypatch, succeed):
    """卸载期间用户将焦点移至其他控件时，无论卸载成功或失败均不得抢占外部焦点。"""
    from PyQt6.QtWidgets import QAbstractButton, QApplication
    import qfluentwidgets

    started, release = Event(), Event()

    class _FakeMessageBox:
        def __init__(self, title, content, parent=None):
            pass

        def exec(self):
            return True

    class _PortableTool:
        def __init__(self):
            self.name = "pandoc"
            self.display_name = "Pandoc"
            self.features = "Markdown 转 PDF"
            self.download_url = "https://example.com"
            self.is_disabled = False
            self.installed = True

        def refresh_status_async(self, cb):
            status = {
                "name": self.name,
                "display_name": self.display_name,
                "features": self.features,
                "download_url": self.download_url,
                "installed": self.installed and not self.is_disabled,
                "disabled": self.is_disabled,
                "source": "portable" if (self.installed and not self.is_disabled) else None,
            }
            QTimer.singleShot(0, lambda: cb(status))
            return None

        def clear_cache(self):
            pass

    tool = _PortableTool()

    def _uninstall(name):
        started.set()
        release.wait(timeout=5)
        if succeed:
            tool.installed = False
            tool.is_disabled = True
        return succeed

    manager = SimpleNamespace(
        get_all=lambda: [tool],
        get_tool=lambda n: tool if n == tool.name else None,
        uninstall_tool=_uninstall,
    )
    monkeypatch.setattr(settings_module, "AppContainer", lambda: SimpleNamespace(external_tool_manager=manager))
    monkeypatch.setattr(settings_module.SettingsInterface, "_manifest_entry", staticmethod(lambda name: None))
    monkeypatch.setattr(qfluentwidgets, "MessageBox", _FakeMessageBox)

    page = settings_module.SettingsInterface()
    qtbot.addWidget(page)
    page.show()
    QApplication.processEvents()
    qtbot.waitUntil(
        lambda: any("便携版" in label.text() for label in page._tool_cards["pandoc"].findChildren(CaptionLabel)),
        timeout=3000,
    )

    uninstall_btn = next(
        (
            btn
            for btn in page._tool_cards["pandoc"].findChildren(QAbstractButton)
            if btn.property(page._TOOL_ACTION_KEY_PROP) == "uninstall"
        ),
        None,
    )
    assert uninstall_btn is not None
    uninstall_btn.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is uninstall_btn

    try:
        page._uninstall_tool("pandoc")
        assert started.wait(timeout=2)
        page.plugin_combo.setFocus()
        QApplication.processEvents()
        assert QApplication.focusWidget() is page.plugin_combo
    finally:
        release.set()

    qtbot.waitUntil(lambda: len(page._uninstall_workers) == 0, timeout=3000)
    if succeed:
        qtbot.waitUntil(
            lambda: any("已禁用" in label.text() for label in page._tool_cards["pandoc"].findChildren(CaptionLabel)),
            timeout=3000,
        )
    else:
        qtbot.waitUntil(lambda: page._tool_cards["pandoc"].isEnabled() is True, timeout=3000)
    QApplication.processEvents()
    assert QApplication.focusWidget() is page.plugin_combo


@pytest.mark.parametrize("scenario", ["success", "failure", "external_focus"])
def test_settings_install_async_preserves_and_falls_back_focus(qtbot, monkeypatch, scenario):
    """异步安装成功后焦点应回退到已安装卡片首个按钮，失败后应恢复到安装按钮，且不抢占外部焦点。"""
    from PyQt6.QtWidgets import QAbstractButton, QApplication

    started, release = Event(), Event()
    should_succeed = scenario in ("success", "external_focus")

    class _InstallableTool:
        executable_names = ("pandoc",)
        portable_subdirs = ("",)

        def __init__(self):
            self.name = "pandoc"
            self.display_name = "Pandoc"
            self.features = "Markdown 转 PDF"
            self.download_url = "https://example.com"
            self.is_disabled = False
            self.installed = False

        def _install_from_package(self, executable_names, portable_subdirs, on_progress=None, should_cancel=None):
            assert current_thread() is not main_thread()
            started.set()
            release.wait(timeout=5)
            if should_succeed:
                self.installed = True
                return True
            return False

        def _find(self):
            return {"found": self.installed, "version": "3.1" if self.installed else None}

        def refresh_status_async(self, cb):
            status = {
                "name": self.name,
                "display_name": self.display_name,
                "features": self.features,
                "download_url": self.download_url,
                "installed": self.installed,
                "disabled": self.is_disabled,
                "source": "portable" if self.installed else None,
            }
            QTimer.singleShot(0, lambda: cb(status))
            return None

        def clear_cache(self):
            pass

    tool = _InstallableTool()
    manager = SimpleNamespace(
        get_all=lambda: [tool],
        get_tool=lambda n: tool if n == tool.name else None,
    )
    monkeypatch.setattr(settings_module, "AppContainer", lambda: SimpleNamespace(external_tool_manager=manager))
    monkeypatch.setattr(settings_module.SettingsInterface, "_manifest_entry", staticmethod(lambda name: {"version": "3.1"}))

    page = settings_module.SettingsInterface()
    qtbot.addWidget(page)
    page.show()
    QApplication.processEvents()
    qtbot.waitUntil(
        lambda: any("未安装" in label.text() for label in page._tool_cards["pandoc"].findChildren(CaptionLabel)),
        timeout=3000,
    )

    def _find_btn(action_key):
        card = page._tool_cards["pandoc"]
        for btn in card.findChildren(QAbstractButton):
            if btn.property(page._TOOL_ACTION_KEY_PROP) == action_key:
                return btn
        return None

    install_btn = _find_btn("install")
    assert install_btn is not None
    install_btn.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is install_btn

    try:
        page._install_tool_async("pandoc")
        assert started.wait(timeout=2)
        assert page._tool_cards["pandoc"].isEnabled() is False

        if scenario == "external_focus":
            page.plugin_combo.setFocus()
            QApplication.processEvents()
            assert QApplication.focusWidget() is page.plugin_combo
    finally:
        release.set()

    qtbot.waitUntil(lambda: len(page._install_workers) == 0, timeout=3000)
    if should_succeed:
        qtbot.waitUntil(
            lambda: any("便携版" in label.text() for label in page._tool_cards["pandoc"].findChildren(CaptionLabel)),
            timeout=3000,
        )
    else:
        qtbot.waitUntil(
            lambda: (
                any("未安装" in label.text() for label in page._tool_cards["pandoc"].findChildren(CaptionLabel))
                and page._tool_cards["pandoc"].isEnabled()
                and _find_btn("install") is not None
                and _find_btn("install") is not install_btn
            ),
            timeout=3000,
        )
    QApplication.processEvents()

    if scenario == "success":
        uninstall_btn = _find_btn("uninstall")
        assert uninstall_btn is not None
        assert QApplication.focusWidget() is uninstall_btn
    elif scenario == "failure":
        new_install_btn = _find_btn("install")
        assert new_install_btn is not None
        assert new_install_btn is not install_btn
        assert QApplication.focusWidget() is new_install_btn
    else:
        assert QApplication.focusWidget() is page.plugin_combo


