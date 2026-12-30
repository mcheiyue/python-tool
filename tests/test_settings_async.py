from threading import Event, current_thread, main_thread
from types import SimpleNamespace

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

