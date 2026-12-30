"""集中式无障碍通知与状态播报封装模块。

统一封装 qfluentwidgets.InfoBar 与 Qt 无障碍播报事件，满足：
- WCAG 2.2 SC 2.2.1 Timing Adjustable（错误默认持久展示，警告/成功支持延长、10 倍延长或持久模式）
- WCAG 2.2 SC 4.1.3 Status Messages（不移动键盘焦点的屏幕阅读器状态播报）
- PyQt6>=6.4.0 兼容（运行时按 hasattr 优先使用 QAccessibleAnnouncementEvent，回退到 QAccessibleEvent）
"""

from __future__ import annotations

from collections.abc import Sequence
import time
from typing import Any, Optional

from PyQt6 import QtGui, sip
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QLabel, QWidget
from qfluentwidgets import InfoBar, InfoBarPosition

from config.loader import ConfigLoader

# 通知时长用户偏好键值与枚举
NOTIFICATION_TIMING_CONFIG_KEY = "app.notification_timing"
NOTIFICATION_TIMING_EXTENDED = "extended"
NOTIFICATION_TIMING_10X = "extended_10x"
NOTIFICATION_TIMING_PERSISTENT = "persistent"

VALID_NOTIFICATION_TIMING_MODES = (
    NOTIFICATION_TIMING_EXTENDED,
    NOTIFICATION_TIMING_10X,
    NOTIFICATION_TIMING_PERSISTENT,
)

# 启用自动消失时的默认延长时长（毫秒，>= 6-8 秒）
DEFAULT_WARNING_DURATION_MS = 8000
DEFAULT_SUCCESS_DURATION_MS = 6000
DEFAULT_INFO_DURATION_MS = 6000
EXTENDED_MULTIPLIER = 10

# 可选 Qt 无障碍 API 引用（PyQt6 不同版本/绑定存在差异，禁止顶层硬导入）
QAccessible = getattr(QtGui, "QAccessible", None)
QAccessibleEvent = getattr(QtGui, "QAccessibleEvent", None)
QAccessibleAnnouncementEvent = getattr(QtGui, "QAccessibleAnnouncementEvent", None)

# 正在显示的错误横幅缓存，用于防止相同错误重复堆叠
_active_error_banners: dict[tuple[int, str, str], Any] = {}

# 节流状态播报缓存：(target_id, throttle_key) -> (last_announce_time, last_percent)
_status_announce_throttle_state: dict[tuple[int, str], tuple[float, int]] = {}
DEFAULT_STATUS_ANNOUNCE_INTERVAL_SEC = 3.0
DEFAULT_STATUS_ANNOUNCE_PERCENT_STEP = 20


def get_notification_timing_mode() -> str:
    """读取用户保存的通知显示时长偏好。"""
    try:
        mode = ConfigLoader().get(
            NOTIFICATION_TIMING_CONFIG_KEY,
            NOTIFICATION_TIMING_EXTENDED,
        )
    except Exception:
        return NOTIFICATION_TIMING_EXTENDED
    if mode in VALID_NOTIFICATION_TIMING_MODES:
        return mode
    return NOTIFICATION_TIMING_EXTENDED


def resolve_notification_duration(
    base_duration: int,
    duration: Optional[int] = None,
    *,
    timing_mode: Optional[str] = None,
) -> int:
    """根据用户偏好计算非错误通知的实际显示时长（毫秒，-1 表示持久显示）。"""
    if duration == -1:
        return -1

    mode = timing_mode if timing_mode in VALID_NOTIFICATION_TIMING_MODES else get_notification_timing_mode()
    if mode == NOTIFICATION_TIMING_PERSISTENT:
        return -1

    effective_base = base_duration if duration is None else max(int(duration), base_duration)
    if mode == NOTIFICATION_TIMING_10X:
        return effective_base * EXTENDED_MULTIPLIER
    return effective_base


def _format_announcement(title: str, content: str) -> str:
    clean_title = (title or "").strip()
    clean_content = (content or "").strip()
    if clean_title and clean_content:
        return f"{clean_title}：{clean_content}"
    return clean_title or clean_content


def _is_widget_alive(widget: Any) -> bool:
    if widget is None:
        return False
    if isinstance(widget, QWidget):
        return not sip.isdeleted(widget)
    return True


def _is_banner_visible(bar: Any) -> bool:
    if bar is None or not isinstance(bar, QWidget):
        return False
    if sip.isdeleted(bar):
        return False
    try:
        return bool(bar.isVisible())
    except RuntimeError:
        return False


def _prune_inactive_error_banners() -> None:
    stale_keys = [
        key for key, bar in list(_active_error_banners.items())
        if not _is_banner_visible(bar)
    ]
    for key in stale_keys:
        _active_error_banners.pop(key, None)


def clear_active_error_banners() -> None:
    """清空活动错误横幅记录（主要用于测试隔离）。"""
    _active_error_banners.clear()


def clear_status_announce_throttle(
    target: Optional[QWidget] = None,
    throttle_key: Optional[str] = None,
) -> None:
    """清空状态播报节流记录（用于任务起止重置或测试隔离）。"""
    if target is None and throttle_key is None:
        _status_announce_throttle_state.clear()
        return
    target_id = id(target) if target is not None else None
    stale_keys = [
        key for key in list(_status_announce_throttle_state.keys())
        if (target_id is None or key[0] == target_id)
        and (throttle_key is None or key[1] == throttle_key)
    ]
    for key in stale_keys:
        _status_announce_throttle_state.pop(key, None)


def _update_fallback_live_region(target: Any, text: str) -> None:
    """在不移动焦点的前提下更新隐藏状态标签的无障碍文本，作为跨版本兜底。"""
    if not isinstance(target, QWidget) or sip.isdeleted(target):
        return
    announcer = getattr(target, "_a11y_status_announcer", None)
    if announcer is None or sip.isdeleted(announcer):
        announcer = QLabel(target)
        announcer.setObjectName("_a11y_status_announcer")
        announcer.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        announcer.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        announcer.hide()
        setattr(target, "_a11y_status_announcer", announcer)
    announcer.setText(text)
    announcer.setAccessibleName(text)
    announcer.setAccessibleDescription(text)


def announce_status(
    target: Optional[QWidget],
    message: str,
    *,
    assertive: bool = False,
) -> bool:
    """向屏幕阅读器发送状态播报事件，且绝不移动键盘焦点。

    优先在 PyQt6 6.8+ 上使用 QAccessibleAnnouncementEvent（Assertive/Polite），
    否则回退到 QAccessible.updateAccessibility(QAccessibleEvent(...)) 以兼容 PyQt6 6.4+。
    """
    text = (message or "").strip()
    if not text:
        return False

    resolved_target = target
    if resolved_target is None:
        resolved_target = QApplication.activeWindow()
    if not _is_widget_alive(resolved_target):
        return False

    _update_fallback_live_region(resolved_target, text)

    qa = QAccessible if QAccessible is not None else getattr(QtGui, "QAccessible", None)
    if qa is None or not hasattr(qa, "updateAccessibility"):
        return False

    announce_cls = (
        QAccessibleAnnouncementEvent
        if QAccessibleAnnouncementEvent is not None
        else getattr(QtGui, "QAccessibleAnnouncementEvent", None)
    )
    if announce_cls is not None:
        event = announce_cls(resolved_target, text)
        politeness_enum = getattr(qa, "AnnouncementPoliteness", None)
        if politeness_enum is not None and hasattr(event, "setPoliteness"):
            politeness = (
                getattr(politeness_enum, "Assertive", None)
                if assertive
                else getattr(politeness_enum, "Polite", None)
            )
            if politeness is not None:
                event.setPoliteness(politeness)
        qa.updateAccessibility(event)
        return True

    event_cls = (
        QAccessibleEvent
        if QAccessibleEvent is not None
        else getattr(QtGui, "QAccessibleEvent", None)
    )
    if event_cls is not None:
        event_enum = getattr(qa, "Event", None)
        if event_enum is not None:
            event_type = (
                getattr(event_enum, "Alert", None)
                if assertive
                else getattr(event_enum, "NameChanged", None)
            )
            if event_type is None:
                event_type = getattr(event_enum, "Alert", None) or getattr(event_enum, "NameChanged", None)
            if event_type is not None:
                event = event_cls(resolved_target, event_type)
                qa.updateAccessibility(event)
                return True

    return False


def set_status_text(
    label: Optional[QWidget],
    text: str,
    *,
    target: Optional[QWidget] = None,
    assertive: bool = False,
    announce: bool = True,
    throttle_sec: Optional[float] = None,
    throttle_key: Optional[str] = None,
    percent: Optional[int] = None,
    percent_step: Optional[int] = None,
) -> bool:
    """更新状态标签文本并在不移动焦点的前提下通过 announce_status 向屏幕阅读器播报。

    支持按时间间隔（throttle_sec）或百分比步长（percent + percent_step）节流，
    避免高频进度更新导致屏幕阅读器语音队列积压。
    """
    if _is_widget_alive(label) and hasattr(label, "setText"):
        label.setText(text)

    clean_text = (text or "").strip()
    if not announce or not clean_text:
        return False

    announce_target = target if target is not None else label
    if throttle_sec is None and percent_step is None:
        return announce_status(announce_target, clean_text, assertive=assertive)

    now = time.time()
    target_id = id(announce_target) if announce_target is not None else 0
    state_key = (target_id, throttle_key or "")
    prev_state = _status_announce_throttle_state.get(state_key)

    should_announce = False
    if prev_state is None:
        should_announce = True
    else:
        last_time, last_percent = prev_state
        reached_interval = throttle_sec is not None and (now - last_time) >= throttle_sec
        reached_step = (
            percent is not None
            and percent_step is not None
            and (
                last_percent < 0
                or percent < last_percent
                or (percent - last_percent) >= percent_step
            )
        )
        reached_end = percent is not None and percent >= 100 and last_percent < 100
        should_announce = reached_interval or reached_step or reached_end

    if not should_announce:
        return False

    announced = announce_status(announce_target, clean_text, assertive=assertive)
    if prev_state is None and _is_widget_alive(announce_target) and hasattr(announce_target, "destroyed"):
        announce_target.destroyed.connect(
            lambda _obj=None, k=state_key: _status_announce_throttle_state.pop(k, None)
        )
    next_percent = percent if percent is not None else (prev_state[1] if prev_state is not None else -1)
    _status_announce_throttle_state[state_key] = (now, next_percent)
    return announced


def _attach_actions(bar: Any, actions: Optional[Sequence[QWidget]]) -> None:
    if bar is None or not actions:
        return
    if hasattr(bar, "addWidget"):
        for widget in actions:
            if widget is not None:
                bar.addWidget(widget)
    if hasattr(bar, "show"):
        bar.show()


def notify_error(
    title: str,
    content: str,
    *,
    parent: Optional[QWidget] = None,
    duration: int = -1,
    isClosable: bool = True,
    position: InfoBarPosition = InfoBarPosition.TOP_RIGHT,
    orient: Qt.Orientation = Qt.Orientation.Horizontal,
    actions: Optional[Sequence[QWidget]] = None,
):
    """显示默认持久展示且可手动关闭的错误横幅，并发送高优先级无障碍播报。

    若相同 (parent, title, content) 的错误横幅已可见，则不重复弹出。
    """
    _prune_inactive_error_banners()
    banner_key = (id(parent) if parent is not None else 0, str(title), str(content))
    existing = _active_error_banners.get(banner_key)
    message = _format_announcement(title, content)
    if _is_banner_visible(existing):
        announce_status(parent or existing, message, assertive=True)
        return existing

    bar = InfoBar.error(
        title=title,
        content=content,
        orient=orient,
        isClosable=isClosable,
        duration=duration,
        position=position,
        parent=parent,
    )
    _attach_actions(bar, actions)
    if _is_banner_visible(bar):
        _active_error_banners[banner_key] = bar
        if hasattr(bar, "destroyed"):
            bar.destroyed.connect(lambda _obj=None, k=banner_key: _active_error_banners.pop(k, None))

    announce_status(parent or bar, message, assertive=True)
    return bar


def notify_warning(
    title: str,
    content: str,
    *,
    parent: Optional[QWidget] = None,
    duration: Optional[int] = None,
    isClosable: bool = True,
    position: InfoBarPosition = InfoBarPosition.TOP_RIGHT,
    orient: Qt.Orientation = Qt.Orientation.Horizontal,
    actions: Optional[Sequence[QWidget]] = None,
):
    """显示遵循用户时长偏好的警告横幅，并发送无障碍状态播报。"""
    resolved_duration = resolve_notification_duration(DEFAULT_WARNING_DURATION_MS, duration)
    bar = InfoBar.warning(
        title=title,
        content=content,
        orient=orient,
        isClosable=isClosable,
        duration=resolved_duration,
        position=position,
        parent=parent,
    )
    _attach_actions(bar, actions)
    announce_status(parent or bar, _format_announcement(title, content), assertive=False)
    return bar


def notify_success(
    title: str,
    content: str,
    *,
    parent: Optional[QWidget] = None,
    duration: Optional[int] = None,
    isClosable: bool = True,
    position: InfoBarPosition = InfoBarPosition.TOP_RIGHT,
    orient: Qt.Orientation = Qt.Orientation.Horizontal,
    actions: Optional[Sequence[QWidget]] = None,
):
    """显示遵循用户时长偏好的成功横幅，并发送无障碍状态播报。"""
    resolved_duration = resolve_notification_duration(DEFAULT_SUCCESS_DURATION_MS, duration)
    bar = InfoBar.success(
        title=title,
        content=content,
        orient=orient,
        isClosable=isClosable,
        duration=resolved_duration,
        position=position,
        parent=parent,
    )
    _attach_actions(bar, actions)
    announce_status(parent or bar, _format_announcement(title, content), assertive=False)
    return bar


def notify_info(
    title: str,
    content: str,
    *,
    parent: Optional[QWidget] = None,
    duration: Optional[int] = None,
    isClosable: bool = True,
    position: InfoBarPosition = InfoBarPosition.TOP_RIGHT,
    orient: Qt.Orientation = Qt.Orientation.Horizontal,
    actions: Optional[Sequence[QWidget]] = None,
):
    """显示遵循用户时长偏好的提示横幅（保留显式 duration=-1 与 isClosable=False），并发送播报。"""
    resolved_duration = resolve_notification_duration(DEFAULT_INFO_DURATION_MS, duration)
    bar = InfoBar.info(
        title=title,
        content=content,
        orient=orient,
        isClosable=isClosable,
        duration=resolved_duration,
        position=position,
        parent=parent,
    )
    _attach_actions(bar, actions)
    announce_status(parent or bar, _format_announcement(title, content), assertive=False)
    return bar
