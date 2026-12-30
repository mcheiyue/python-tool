import pytest
from PyQt6.QtWidgets import QApplication
from ui.widgets.enhanced_progress import EnhancedProgressBar
from core.utils.fuzzy_search import FuzzySearchEngine, SearchResult
from ui.design_system import Margins, Spacing, Colors

# Use pytest-qt's qapp fixture implicitly or explicitly

def test_enhanced_progress_bar_initialization(qapp):
    """Test if EnhancedProgressBar initializes correctly"""
    progress = EnhancedProgressBar()
    assert progress.progress_bar.value() == 0
    assert progress.status_label.text() == "准备就绪"

def test_enhanced_progress_bar_update(qapp):
    """Test updating progress bar"""
    progress = EnhancedProgressBar()
    progress.start(100)
    
    progress.update_progress(50, 100, "Processing")
    assert progress.progress_bar.value() == 50
    assert "Processing" in progress.status_label.text()

def test_fuzzy_search_engine():
    """Test fuzzy search logic"""
    # Mock data matches Dict[str, str] -> {name: desc}
    items = {
        "PDF 合并": "Merge multiple PDFs",
        "PDF 拆分": "Split PDF files",
        "图片转换": "Convert images"
    }
    
    engine = FuzzySearchEngine(items)
    
    # Test 1: Exact Match
    results = engine.search("PDF 合并")
    assert results[0].name == "PDF 合并"
    assert results[0].score == 100
    
    # Test 2: Pinyin First Letter (tupian -> tp)
    # Note: "图片转换" pinyin is "tupianzhuanhuan", initials "tpzh"
    results = engine.search("tp")
    if results: # Check if pypinyin is installed and working
        assert results[0].name == "图片转换"
        assert results[0].match_type == 'pinyin_initial'
    
    # Test 3: Pinyin Full (hebing)
    results = engine.search("hebing")
    if results:
        assert results[0].name == "PDF 合并"
    
    # Test 4: Description Match
    results = engine.search("Merge")
    assert len(results) > 0
    assert results[0].name == "PDF 合并"
    assert results[0].match_type == 'desc'

def test_design_system_constants():
    """Test if design system constants are importable and have correct values"""
    assert isinstance(Margins.PAGE, tuple)
    assert len(Margins.PAGE) == 4
    assert Spacing.MD == 16
    assert Colors.ERROR_LIGHT.startswith("#")


def _make_fake_qaccessible(*, with_announcement_event: bool):
    """构造用于单测的 QAccessible / QAccessibleEvent / QAccessibleAnnouncementEvent 桩。"""
    events = []

    class _Politeness:
        Polite = "Polite"
        Assertive = "Assertive"

    class _EventEnum:
        Alert = "Alert"
        NameChanged = "NameChanged"

    class _FakeQAccessible:
        AnnouncementPoliteness = _Politeness
        Event = _EventEnum

        @staticmethod
        def updateAccessibility(event):
            events.append(event)

    class _FakeAnnouncementEvent:
        def __init__(self, obj, message):
            self.obj = obj
            self.message = message
            self.politeness = None

        def setPoliteness(self, politeness):
            self.politeness = politeness

    class _FakeAccessibleEvent:
        def __init__(self, obj, event_type):
            self.obj = obj
            self.event_type = event_type

    return (
        events,
        _FakeQAccessible,
        _FakeAnnouncementEvent if with_announcement_event else None,
        _FakeAccessibleEvent,
    )


def test_notify_error_persistent_closable_actions_and_dedup(qtbot, monkeypatch):
    """notify_error 应默认持久显示、可关闭、支持操作按钮、防重复且不移动焦点。"""
    from PyQt6.QtWidgets import QLineEdit, QVBoxLayout, QWidget
    from qfluentwidgets import PushButton
    import ui.widgets.notifications as notif

    notif.clear_active_error_banners()
    events, fake_qa, fake_announce, fake_event = _make_fake_qaccessible(with_announcement_event=True)
    monkeypatch.setattr(notif, "QAccessible", fake_qa)
    monkeypatch.setattr(notif, "QAccessibleAnnouncementEvent", fake_announce)
    monkeypatch.setattr(notif, "QAccessibleEvent", fake_event)

    host = QWidget()
    layout = QVBoxLayout(host)
    edit = QLineEdit(host)
    layout.addWidget(edit)
    qtbot.addWidget(host)
    host.show()
    edit.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is edit

    action_btn = PushButton("重试")
    bar1 = notif.notify_error("导出失败", "磁盘空间不足", parent=host, actions=[action_btn])
    QApplication.processEvents()

    assert bar1 is not None
    assert bar1.duration == -1
    assert bar1.isClosable is True
    assert bar1.isVisible() is True
    assert action_btn.parentWidget() is not None
    assert QApplication.focusWidget() is edit
    assert len(events) == 1
    assert events[0].politeness == "Assertive"
    assert "导出失败" in events[0].message and "磁盘空间不足" in events[0].message

    # 相同错误横幅仍在显示时，不重复弹出新横幅
    bar2 = notif.notify_error("导出失败", "磁盘空间不足", parent=host)
    assert bar2 is bar1
    assert QApplication.focusWidget() is edit

    # 关闭原横幅后，允许再次弹出
    bar1.close()
    QApplication.processEvents()
    bar3 = notif.notify_error("导出失败", "磁盘空间不足", parent=host)
    assert bar3 is not bar1
    bar3.close()
    QApplication.processEvents()
    notif.clear_active_error_banners()


def test_notification_timing_preferences_and_fallback_event(qtbot, monkeypatch, tmp_path):
    """验证通知时长偏好（延长默认/10倍延长/持久显示）及 PyQt6 6.4-6.7 QAccessibleEvent 回退路径。"""
    from PyQt6.QtWidgets import QWidget
    import config.loader as loader_mod
    import ui.widgets.notifications as notif

    monkeypatch.setattr(loader_mod, "get_data_root", lambda: tmp_path)
    loader_mod.ConfigLoader.clear_cache()

    recorded = []

    class _FakeInfoBar:
        @staticmethod
        def warning(**kwargs):
            recorded.append(("warning", kwargs))
            return None

        @staticmethod
        def success(**kwargs):
            recorded.append(("success", kwargs))
            return None

        @staticmethod
        def info(**kwargs):
            recorded.append(("info", kwargs))
            return None

        @staticmethod
        def error(**kwargs):
            recorded.append(("error", kwargs))
            return None

    events, fake_qa, _, fake_event = _make_fake_qaccessible(with_announcement_event=False)
    monkeypatch.setattr(notif, "InfoBar", _FakeInfoBar)
    monkeypatch.setattr(notif, "QAccessible", fake_qa)
    monkeypatch.setattr(notif, "QAccessibleAnnouncementEvent", None)
    monkeypatch.setattr(notif, "QAccessibleEvent", fake_event)

    host = QWidget()
    qtbot.addWidget(host)

    # 1. 默认延长时长（warning >= 8000ms, success >= 6000ms）
    notif.notify_warning("提示", "请先添加文件", parent=host)
    notif.notify_success("已复制", "Hex 已复制", parent=host)
    assert recorded[0][1]["duration"] >= 8000
    assert recorded[1][1]["duration"] >= 6000
    assert events[-1].event_type == "NameChanged"

    # 2. 10 倍延长时长
    loader_mod.ConfigLoader().set(notif.NOTIFICATION_TIMING_CONFIG_KEY, notif.NOTIFICATION_TIMING_10X)
    recorded.clear()
    notif.notify_warning("提示", "请先添加文件", parent=host)
    notif.notify_success("已复制", "Hex 已复制", parent=host)
    assert recorded[0][1]["duration"] == notif.DEFAULT_WARNING_DURATION_MS * 10
    assert recorded[1][1]["duration"] == notif.DEFAULT_SUCCESS_DURATION_MS * 10

    # 3. 持久显示直到手动关闭
    loader_mod.ConfigLoader().set(notif.NOTIFICATION_TIMING_CONFIG_KEY, notif.NOTIFICATION_TIMING_PERSISTENT)
    recorded.clear()
    notif.notify_warning("提示", "请先添加文件", parent=host)
    notif.notify_success("已复制", "Hex 已复制", parent=host)
    assert recorded[0][1]["duration"] == -1
    assert recorded[1][1]["duration"] == -1

    # 4. 显式传入 duration=-1 与 isClosable=False（如关机退出横幅）始终保留
    recorded.clear()
    notif.notify_info("正在退出", "正在结束后台任务", duration=-1, isClosable=False, parent=host)
    assert recorded[0][1]["duration"] == -1
    assert recorded[0][1]["isClosable"] is False

    # 5. 错误走 Alert 回退事件
    notif.notify_error("错误", "处理失败", parent=host)
    assert events[-1].event_type == "Alert"
    loader_mod.ConfigLoader.clear_cache()


def test_progress_widgets_throttled_announcements_without_focus_change(qtbot, monkeypatch):
    """EnhancedProgressBar 与 CancellableProgressWidget 应节流发送无障碍播报且不移动焦点。"""
    from PyQt6.QtWidgets import QLineEdit, QVBoxLayout, QWidget
    from ui.widgets.cancellable_progress import CancellableProgressWidget
    import ui.widgets.enhanced_progress as ep_mod
    import ui.widgets.notifications as notif

    events, fake_qa, fake_announce, fake_event = _make_fake_qaccessible(with_announcement_event=True)
    monkeypatch.setattr(notif, "QAccessible", fake_qa)
    monkeypatch.setattr(notif, "QAccessibleAnnouncementEvent", fake_announce)
    monkeypatch.setattr(notif, "QAccessibleEvent", fake_event)

    fake_now = [100.0]
    monkeypatch.setattr(ep_mod.time, "time", lambda: fake_now[0])

    host = QWidget()
    layout = QVBoxLayout(host)
    edit = QLineEdit(host)
    progress = EnhancedProgressBar(host)
    cancellable = CancellableProgressWidget(host)
    layout.addWidget(edit)
    layout.addWidget(progress)
    layout.addWidget(cancellable)
    qtbot.addWidget(host)
    host.show()
    edit.setFocus()
    QApplication.processEvents()

    # EnhancedProgressBar 节流：快速 1%..19% 不应洪泛播报，到 20% 才触发
    progress.start(100)
    assert len(events) == 1
    assert "开始处理" in events[-1].message

    for i in range(1, 20):
        fake_now[0] += 0.05
        progress.update_progress(i, 100, "转换中")
    assert len(events) == 1, f"未达 20% 或 3 秒阈值不应重复播报：{events}"

    progress.update_progress(20, 100, "转换中")
    assert len(events) == 2
    assert "20%" in events[-1].message

    # 超过 3 秒即使进度增量不足 20% 也应播报
    fake_now[0] += 3.5
    progress.update_progress(25, 100, "转换中")
    assert len(events) == 3
    assert "25%" in events[-1].message

    progress.stop()
    assert len(events) == 4
    assert "已完成" in events[-1].message

    progress.reset()
    assert len(events) == 5
    assert "准备就绪" in events[-1].message
    assert QApplication.focusWidget() is edit

    # CancellableProgressWidget 取消与完成/失败播报不抢占焦点
    events.clear()
    cancellable.start(10)
    cancellable.cancel_btn.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is cancellable.cancel_btn

    cancellable._on_cancel_clicked()
    assert any("正在取消任务" in e.message for e in events)

    events.clear()
    cancellable.set_complete(success=False, cancelled=False)
    assert len(events) == 1
    assert "处理失败" in events[0].message
    assert events[0].politeness == "Assertive"

    events.clear()
    cancellable.set_complete(success=False, cancelled=True)
    assert len(events) == 1
    assert "任务已取消" in events[0].message
    assert events[0].politeness == "Polite"

    events.clear()
    cancellable.set_complete(success=True, cancelled=False)
    assert len(events) == 1
    assert "已完成" in events[0].message
    assert events[0].politeness == "Polite"


def test_no_direct_infobar_calls_outside_notifications_module():
    """ui/ 下除 notifications.py 外不得直接调用 InfoBar.error/warning/success/info。"""
    import pathlib
    import re

    ui_root = pathlib.Path(__file__).resolve().parent.parent / "ui"
    offenders = []
    for path in sorted(ui_root.rglob("*.py")):
        if path.name == "notifications.py" and path.parent.name == "widgets":
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"\bInfoBar\.(error|warning|success|info)\b", text):
            offenders.append(path.relative_to(ui_root.parent).as_posix())
    assert offenders == [], f"发现未迁移的直接 InfoBar 调用: {offenders}"


def test_ui_widgets_exports_notification_helpers():
    """ui.widgets 应导出所有集中式通知与播报辅助函数。"""
    from ui.widgets import (
        announce_status,
        notify_error,
        notify_info,
        notify_success,
        notify_warning,
        set_status_text,
    )

    assert all(
        callable(fn)
        for fn in (
            notify_error,
            notify_warning,
            notify_success,
            notify_info,
            announce_status,
            set_status_text,
        )
    )


def test_set_status_text_throttling_politeness_focus_and_fallback(qtbot, monkeypatch):
    """set_status_text 应更新文本、支持礼貌/断言级别与节流、保持焦点并兼容 QAccessibleEvent 回退。"""
    from PyQt6.QtWidgets import QLabel, QLineEdit, QVBoxLayout, QWidget
    import ui.widgets.notifications as notif

    notif.clear_status_announce_throttle()
    events, fake_qa, fake_announce, fake_event = _make_fake_qaccessible(with_announcement_event=True)
    monkeypatch.setattr(notif, "QAccessible", fake_qa)
    monkeypatch.setattr(notif, "QAccessibleAnnouncementEvent", fake_announce)
    monkeypatch.setattr(notif, "QAccessibleEvent", fake_event)

    fake_now = [200.0]
    monkeypatch.setattr(notif.time, "time", lambda: fake_now[0])

    host = QWidget()
    layout = QVBoxLayout(host)
    edit = QLineEdit(host)
    label = QLabel("", host)
    layout.addWidget(edit)
    layout.addWidget(label)
    qtbot.addWidget(host)
    host.show()
    edit.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is edit

    # 1. 非节流礼貌与断言播报 + 焦点保持
    assert notif.set_status_text(label, "正在检测 Pandoc…", target=host, assertive=False) is True
    assert label.text() == "正在检测 Pandoc…"
    assert len(events) == 1
    assert events[-1].politeness == "Polite"
    assert QApplication.focusWidget() is edit

    assert notif.set_status_text(label, "Pandoc 未安装", target=host, assertive=True) is True
    assert label.text() == "Pandoc 未安装"
    assert len(events) == 2
    assert events[-1].politeness == "Assertive"
    assert QApplication.focusWidget() is edit

    # 2. 空文本与 announce=False 只更新标签，不触发播报
    assert notif.set_status_text(label, "", target=host) is False
    assert label.text() == ""
    assert notif.set_status_text(label, "仅视觉更新", target=host, announce=False) is False
    assert label.text() == "仅视觉更新"
    assert len(events) == 2

    # 3. 节流：首次播报，中间快速增量抑制，达到 20% 步长 / 3 秒间隔 / 100% 完成时播报
    events.clear()
    assert notif.set_status_text(
        label, "[1/100] a.docx", target=host, throttle_sec=3.0, throttle_key="prog", percent=1, percent_step=20
    ) is True
    assert len(events) == 1

    for i in range(2, 21):
        fake_now[0] += 0.05
        announced = notif.set_status_text(
            label, f"[{i}/100] f{i}.docx", target=host, throttle_sec=3.0, throttle_key="prog", percent=i, percent_step=20
        )
        assert announced is False
    assert label.text() == "[20/100] f20.docx"
    assert len(events) == 1

    # 达到 +20% 步长 (21 - 1 == 20)
    assert notif.set_status_text(
        label, "[21/100] f21.docx", target=host, throttle_sec=3.0, throttle_key="prog", percent=21, percent_step=20
    ) is True
    assert len(events) == 2

    # 达到 3 秒时间间隔
    fake_now[0] += 3.5
    assert notif.set_status_text(
        label, "[25/100] f25.docx", target=host, throttle_sec=3.0, throttle_key="prog", percent=25, percent_step=20
    ) is True
    assert len(events) == 3

    # 达到 100% 强制播报
    fake_now[0] += 0.1
    assert notif.set_status_text(
        label, "[100/100] done.docx", target=host, throttle_sec=3.0, throttle_key="prog", percent=100, percent_step=20
    ) is True
    assert len(events) == 4
    assert QApplication.focusWidget() is edit

    # 4. PyQt6 6.4-6.7 QAccessibleEvent 回退路径
    fb_events, fb_qa, _, fb_event = _make_fake_qaccessible(with_announcement_event=False)
    monkeypatch.setattr(notif, "QAccessible", fb_qa)
    monkeypatch.setattr(notif, "QAccessibleAnnouncementEvent", None)
    monkeypatch.setattr(notif, "QAccessibleEvent", fb_event)

    assert notif.set_status_text(label, "已就绪", target=host, assertive=False) is True
    assert fb_events[-1].event_type == "NameChanged"
    assert notif.set_status_text(label, "组件缺失", target=host, assertive=True) is True
    assert fb_events[-1].event_type == "Alert"
    notif.clear_status_announce_throttle()
