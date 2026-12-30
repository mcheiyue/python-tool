"""
外部工具状态栏组件

封装外部依赖（Ghostscript、Pandoc、LibreOffice 等）的状态指示行、
明暗主题同步、异步检测代际校验、运行前校验与组件管理跳转。
"""

from collections.abc import Callable
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QWidget
from qfluentwidgets import BodyLabel, FluentIcon as FIF, IconWidget, PushButton

from ui.design_system import Colors, Margins, bind_theme_change
from ui.widgets.notifications import set_status_text


class ExternalToolStatusBar(QWidget):
    """自包含的外部工具状态栏组件。"""

    availability_changed = pyqtSignal(bool)

    def __init__(
        self,
        display_name: str,
        tool_getter: Callable[[], Any],
        parent: QWidget | None = None,
        *,
        pre_check: Callable[[], str | tuple[str, bool] | None] | None = None,
        ready_formatter: Callable[[dict], str] | None = None,
    ):
        super().__init__(parent=parent)
        self._display_name = display_name
        self._tool_getter = tool_getter
        self._pre_check = pre_check
        self._ready_formatter = ready_formatter

        self._is_available = False
        self._status_generation = 0
        self._status_worker = None
        self._status_tone = "busy"

        self._setup_ui()
        bind_theme_change(self, self._apply_icon_theme, apply_now=False)

    def _setup_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(*Margins.ZERO)

        self.status_icon = IconWidget(FIF.INFO, self)
        self.status_icon.setFixedSize(18, 18)
        self.status_label = BodyLabel(f"{self._display_name} 状态检查中...", self)

        self.action_btn = PushButton(FIF.SETTING, "管理组件", self)
        self.action_btn.clicked.connect(self.open_settings)
        self.action_btn.hide()

        layout.addWidget(self.status_icon)
        layout.addSpacing(10)
        layout.addWidget(self.status_label)
        layout.addStretch(1)
        layout.addWidget(self.action_btn)

    @property
    def is_available(self) -> bool:
        return self._is_available

    @is_available.setter
    def is_available(self, value: bool):
        self._is_available = bool(value)

    def _apply_icon_theme(self):
        tone_map = {
            "busy": Colors.text_muted,
            "ready": Colors.success,
            "error": Colors.error,
        }
        color = tone_map.get(self._status_tone, Colors.text_muted)()
        self.status_icon.setStyleSheet(f"IconWidget {{ color: {color}; }}")

    def set_busy(self, text: str):
        """准备中：既不是就绪也不是错误，避免把耗时解压误报成不可用。"""
        self._status_tone = "busy"
        self.status_icon.setIcon(FIF.SYNC)
        self._apply_icon_theme()
        set_status_text(self.status_label, text, target=self, assertive=False)
        self.status_label.setTextColor(Colors.TEXT_MUTED_LIGHT, Colors.TEXT_MUTED_DARK)
        self.action_btn.hide()

    def set_ready(self, text: str):
        """设置就绪状态。"""
        self._status_tone = "ready"
        self.status_icon.setIcon(FIF.ACCEPT)
        self._apply_icon_theme()
        set_status_text(self.status_label, text, target=self, assertive=False)
        self.status_label.setTextColor(Colors.SUCCESS_LIGHT, Colors.SUCCESS_DARK)
        self.action_btn.hide()

    def set_error(self, text: str, show_btn: bool = False):
        """设置错误状态。"""
        self._status_tone = "error"
        self.status_icon.setIcon(FIF.CANCEL)
        self._apply_icon_theme()
        set_status_text(self.status_label, text, target=self, assertive=True)
        self.status_label.setTextColor(Colors.ERROR_LIGHT, Colors.ERROR_DARK)
        if show_btn:
            self.action_btn.show()
        else:
            self.action_btn.hide()

    def open_settings(self):
        """跳转到设置页面。"""
        window = self.window()
        if hasattr(window, "switch_to_settings"):
            window.switch_to_settings()

    def invalidate(self):
        """使尚未返回的异步状态回调失效。"""
        self._status_generation += 1

    def refresh_status(self):
        """异步检测外部工具状态：解压/版本探测可达秒级，不能卡住 UI 线程。"""
        self._status_generation += 1
        generation = self._status_generation

        if self._pre_check is not None:
            pre_error = self._pre_check()
            if pre_error:
                if isinstance(pre_error, tuple):
                    text, show_btn = pre_error
                    self.set_error(text, show_btn=show_btn)
                else:
                    self.set_error(pre_error, show_btn=False)
                self.availability_changed.emit(self._is_available)
                return

        tool = self._tool_getter() if self._tool_getter is not None else None
        if not tool:
            self._is_available = False
            self.set_error("内部错误: 未找到组件管理器")
            self.availability_changed.emit(False)
            return

        self.set_busy(f"正在准备 {self._display_name}…")
        self.availability_changed.emit(self._is_available)

        def _apply(status, request=generation):
            if request != self._status_generation or sip.isdeleted(self):
                return
            if not status or status.get("disabled"):
                self._is_available = False
                self.set_error(f"{self._display_name} 组件已禁用 (点击管理启用)", show_btn=True)
            elif status.get("installed"):
                self._is_available = True
                if self._ready_formatter is not None:
                    ready_text = self._ready_formatter(status)
                else:
                    source = "便携版" if status.get("source") == "portable" else "系统版"
                    ready_text = f"{self._display_name} 已就绪 ({source})"
                self.set_ready(ready_text)
            else:
                self._is_available = False
                self.set_error(f"缺少 {self._display_name} 组件 (点击管理安装)", show_btn=True)
            self.availability_changed.emit(self._is_available)

        self._status_worker = tool.refresh_status_async(_apply)

    def verify_ready(self, on_ready: Callable[[dict | None, bool], None]):
        """执行运行前异步校验，与 refresh_status 共享代际计数器。"""
        self._status_generation += 1
        generation = self._status_generation

        tool = self._tool_getter() if self._tool_getter is not None else None
        if not tool:
            self._is_available = False
            self.set_error("内部错误: 未找到组件管理器")
            on_ready(None, False)
            return

        self.set_busy(f"正在准备 {self._display_name}…")

        def _apply(status, request=generation):
            if request != self._status_generation or sip.isdeleted(self):
                return
            is_ready = bool(
                status and status.get("installed") and not status.get("disabled")
            )
            self._is_available = is_ready
            on_ready(status, is_ready)

        self._status_worker = tool.refresh_status_async(_apply)

    def closeEvent(self, event):
        """关闭时使尚未返回的异步状态回调失效。"""
        self.invalidate()
        super().closeEvent(event)
