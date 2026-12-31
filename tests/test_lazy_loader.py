"""UILazyLoader 惰性占位 UI、定时器与动画生命周期回归测试。"""
import sys
import types

import pytest
from PyQt6.QtCore import QAbstractAnimation, QCoreApplication, QEvent, QTimer, Qt
from PyQt6.QtWidgets import QApplication, QWidget
from qfluentwidgets import IndeterminateProgressRing

from core.utils.lazy_loader import UILazyLoader


class _DummyInterface(QWidget):
    def __init__(self, parent=None, *, tag="default"):
        super().__init__(parent)
        self.tag = tag
        self.setObjectName(f"dummy_{tag}")

    def custom_action(self):
        return f"action:{self.tag}"


def _cleanup_widgets(*widgets):
    for widget in widgets:
        widget.close()
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _register_dummy_module(monkeypatch, module_name, cls=_DummyInterface):
    mod = types.ModuleType(module_name)
    mod.DummyInterface = cls
    monkeypatch.setitem(sys.modules, module_name, mod)
    return mod


def test_init_defers_placeholder_ui_timer_and_animations(qapp):
    """未显示前初始化不得创建任何占位子控件、QTimer 或运行中的加载动画。"""
    loader = UILazyLoader("nonexistent.module", "DemoInterface", tag="demo")
    try:
        assert loader.objectName() == "lazy_DemoInterface"
        assert loader.focusPolicy() == Qt.FocusPolicy.ClickFocus
        assert loader.LOAD_TIMEOUT_MS == 10000

        assert loader.loading_ring is None
        assert loader.loading_label is None
        assert loader.error_label is None
        assert loader.retry_btn is None
        assert loader._timeout_timer is None
        assert loader.layout() is None

        assert loader.findChildren(QWidget) == []
        assert loader.findChildren(QTimer) == []
        assert loader.findChildren(IndeterminateProgressRing) == []

        with pytest.raises(AttributeError, match="Module not loaded yet"):
            _ = loader.custom_action
    finally:
        _cleanup_widgets(loader)


def test_ensure_helpers_are_idempotent_and_ring_starts_stopped(qapp):
    """_ensure_loading_ui 与 _ensure_timeout_timer 幂等，且进度环默认不启动。"""
    loader = UILazyLoader("nonexistent.module", "IdempotentInterface")
    try:
        loader._ensure_loading_ui()
        ring_first = loader.loading_ring
        label_first = loader.loading_label
        error_first = loader.error_label
        retry_first = loader.retry_btn
        layout_first = loader._placeholder_layout

        assert ring_first is not None
        assert ring_first.aniGroup.state() == QAbstractAnimation.State.Stopped

        loader._ensure_loading_ui()
        assert loader.loading_ring is ring_first
        assert loader.loading_label is label_first
        assert loader.error_label is error_first
        assert loader.retry_btn is retry_first
        assert loader._placeholder_layout is layout_first
        assert len(loader.findChildren(IndeterminateProgressRing)) == 1

        timer_first = loader._ensure_timeout_timer()
        timer_second = loader._ensure_timeout_timer()
        assert timer_first is timer_second
        assert timer_first.isSingleShot() is True
        assert len(loader.findChildren(QTimer)) == 1
    finally:
        _cleanup_widgets(loader)


def test_show_event_creates_placeholder_starts_ring_and_replaces_cleanly(qapp, monkeypatch):
    """首次显示时惰性构建占位 UI 并启动动画，替换后停止并清理占位控件。"""
    mod_name = "_test_lazy_loader_show_mod"
    _register_dummy_module(monkeypatch, mod_name)

    scheduled = []
    monkeypatch.setattr(QTimer, "singleShot", lambda ms, cb: scheduled.append((ms, cb)))

    loader = UILazyLoader(mod_name, "DummyInterface", tag="shown")
    try:
        loader.show()
        QApplication.processEvents()

        assert loader.loading_ring is not None
        assert loader.loading_ring.aniGroup.state() == QAbstractAnimation.State.Running
        assert loader._timeout_timer is None
        assert len(scheduled) == 1
        assert scheduled[0][0] == 50

        ring = loader.loading_ring
        stop_calls = []
        orig_stop = ring.stop

        def _tracked_stop():
            stop_calls.append(True)
            orig_stop()

        ring.stop = _tracked_stop

        # 触发延迟加载回调
        scheduled[0][1]()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()

        assert loader._is_loaded is True
        assert loader._is_loading is False
        assert len(stop_calls) >= 1
        assert loader.loading_ring is None
        assert loader.loading_label is None
        assert loader.error_label is None
        assert loader.retry_btn is None
        assert loader._placeholder_layout is None
        assert loader.findChildren(IndeterminateProgressRing) == []
        assert loader.objectName() == "dummy_shown"
        assert loader.custom_action() == "action:shown"
    finally:
        _cleanup_widgets(loader)


def test_hide_and_show_during_loading_stop_and_resume_ring(qapp, monkeypatch):
    """加载中隐藏页面会停止动画，重新显示且仍处于加载中时恢复动画。"""
    monkeypatch.setattr(QTimer, "singleShot", lambda ms, cb: None)

    loader = UILazyLoader("nonexistent.module", "HideShowInterface")
    try:
        loader.show()
        QApplication.processEvents()
        loader._is_loading = True
        assert loader.loading_ring.aniGroup.state() == QAbstractAnimation.State.Running

        loader.hide()
        QApplication.processEvents()
        assert loader.loading_ring.aniGroup.state() == QAbstractAnimation.State.Stopped

        loader.show()
        QApplication.processEvents()
        assert loader.loading_ring.aniGroup.state() == QAbstractAnimation.State.Running
    finally:
        loader._is_loading = False
        _cleanup_widgets(loader)


def test_import_error_and_retry_manage_ring_lifecycle(qapp, monkeypatch):
    """导入异常时停止并隐藏进度环，点击重试后在可见状态下重新启动并完成加载。"""
    monkeypatch.setattr(QTimer, "singleShot", lambda ms, cb: None)
    mod_name = "_test_lazy_loader_retry_mod"

    should_fail = {"value": True}

    class _FlakyInterface(_DummyInterface):
        def __init__(self, parent=None):
            if should_fail["value"]:
                raise RuntimeError("boom")
            super().__init__(parent, tag="recovered")

    _register_dummy_module(monkeypatch, mod_name, cls=_FlakyInterface)

    loader = UILazyLoader(mod_name, "DummyInterface")
    try:
        loader.show()
        QApplication.processEvents()
        ring = loader.loading_ring
        stop_calls = []
        start_calls = []
        orig_stop = ring.stop
        orig_start = ring.start

        def _tracked_stop():
            stop_calls.append(True)
            orig_stop()

        def _tracked_start():
            start_calls.append(True)
            orig_start()

        ring.stop = _tracked_stop
        ring.start = _tracked_start

        loader._load_target_interface()
        QApplication.processEvents()

        assert loader._is_loaded is False
        assert loader._is_loading is False
        assert len(stop_calls) >= 1
        assert ring.aniGroup.state() == QAbstractAnimation.State.Stopped
        assert ring.isHidden() is True
        assert loader.error_label.isHidden() is False
        assert loader.retry_btn.isHidden() is False
        assert "boom" in loader.error_label.text()

        # 恢复正常后点击重试
        should_fail["value"] = False
        start_before_retry = len(start_calls)
        loader.retry_btn.click()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()

        assert len(start_calls) > start_before_retry
        assert loader._is_loaded is True
        assert loader.objectName() == "dummy_recovered"
        assert loader.loading_ring is None
    finally:
        _cleanup_widgets(loader)


def test_timeout_stops_and_hides_ring(qapp, monkeypatch):
    """加载超时时应显式停止并隐藏进度环，同时展示重试按钮。"""
    monkeypatch.setattr(QTimer, "singleShot", lambda ms, cb: None)

    loader = UILazyLoader("nonexistent.module", "TimeoutInterface")
    try:
        loader.show()
        QApplication.processEvents()
        loader._is_loading = True
        ring = loader.loading_ring
        assert ring.aniGroup.state() == QAbstractAnimation.State.Running

        loader._on_timeout()
        QApplication.processEvents()

        assert loader._is_loading is False
        assert ring.aniGroup.state() == QAbstractAnimation.State.Stopped
        assert ring.isHidden() is True
        assert loader.retry_btn.isHidden() is False
        assert "超时" in loader.error_label.text()
    finally:
        _cleanup_widgets(loader)


def test_direct_load_without_show_event_works_without_background_animation(qapp, monkeypatch):
    """未经过 showEvent 直接调用 _load_target_interface 也能正常工作且不在隐藏态启动动画。"""
    mod_name = "_test_lazy_loader_direct_mod"
    ring_started_during_init = []

    class _InspectingInterface(_DummyInterface):
        def __init__(self, parent=None):
            ring_started_during_init.append(
                loader.loading_ring.aniGroup.state() == QAbstractAnimation.State.Running
            )
            super().__init__(parent, tag="direct")

    _register_dummy_module(monkeypatch, mod_name, cls=_InspectingInterface)

    loader = UILazyLoader(mod_name, "DummyInterface")
    try:
        loader._load_target_interface()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()

        assert ring_started_during_init == [False]
        assert loader._is_loaded is True
        assert loader._timeout_timer is not None
        assert loader._timeout_timer.isActive() is False
        assert loader.objectName() == "dummy_direct"
        assert loader.custom_action() == "action:direct"
    finally:
        _cleanup_widgets(loader)


def test_replace_ui_handles_uninitialized_placeholder_and_focus_transfer(qapp):
    """即使占位 UI 尚未创建，_replace_ui 也能安全挂载真实界面并转移焦点。"""
    loader = UILazyLoader("nonexistent.module", "DirectReplaceInterface")
    try:
        # 未调用 show() 与 _ensure_loading_ui()，占位控件与布局均为 None
        assert loader.loading_ring is None
        assert loader._placeholder_layout is None

        loader.focus_target()
        loader._real_interface = _DummyInterface(tag="replaced")
        loader._replace_ui()
        loader._is_loaded = True
        loader.show()
        loader.focus_target()
        QApplication.processEvents()

        assert loader.objectName() == "dummy_replaced"
        assert loader._pending_focus is False
        assert loader.focusWidget() is loader._real_interface or loader._real_interface.hasFocus()
    finally:
        _cleanup_widgets(loader)
