import os
import webbrowser
import subprocess
from PyQt6 import sip
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
)
from PyQt6.QtCore import Qt, QTimer
from qfluentwidgets import (SubtitleLabel, BodyLabel, CardWidget, IconWidget,
                             ComboBox, Theme, setTheme, FluentIcon as FIF,
                             PushButton, ToolButton, CaptionLabel,
                             InfoBarPosition)
from app.container import AppContainer
from core.external_tools.base import ExternalTool
from config.loader import ConfigLoader
from ui.accessibility import apply_accessible_metadata, bind_label
from ui.design_system import Colors, Margins, Spacing, bind_theme_change
from ui.widgets.notifications import (
    DEFAULT_STATUS_ANNOUNCE_INTERVAL_SEC,
    DEFAULT_STATUS_ANNOUNCE_PERCENT_STEP,
    NOTIFICATION_TIMING_10X,
    NOTIFICATION_TIMING_CONFIG_KEY,
    NOTIFICATION_TIMING_EXTENDED,
    NOTIFICATION_TIMING_PERSISTENT,
    announce_status,
    clear_status_announce_throttle,
    notify_error,
    notify_info,
    notify_success,
    notify_warning,
    set_status_text,
)

class SettingsInterface(QWidget):
    _TOOL_ACTION_KEY_PROP = "tool_action_key"
    _TOOL_CARD_RETIRING_PROP = "_tool_card_retiring"

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("settings_interface")
        
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(*Margins.PAGE)
        self.vbox.setSpacing(Spacing.LG)

        self.title = SubtitleLabel("设置", self)
        self.vbox.addWidget(self.title)

        self.card = CardWidget(self)
        self.card_layout = QHBoxLayout(self.card)
        self.card_layout.setContentsMargins(20, 10, 20, 10)

        self.icon = IconWidget(FIF.BRUSH)
        self.icon.setFixedSize(18, 18)
        
        self.label = BodyLabel("应用主题", self)
        
        self.combo = ComboBox(self)
        self.combo.addItems(["跟随系统", "浅色模式", "深色模式"])
        self.combo.setFixedWidth(150)
        bind_label(self.label, self.combo, description="选择应用的外观主题模式")
        
        # Load saved theme
        config = ConfigLoader()
        mode = config.get("app.theme_mode", "Auto")
        if mode == "Light":
            self.combo.setCurrentIndex(1)
        elif mode == "Dark":
            self.combo.setCurrentIndex(2)
        else:
            self.combo.setCurrentIndex(0)
            
        self.combo.currentIndexChanged.connect(self.on_changed)
        
        self.card_layout.addWidget(self.icon)
        self.card_layout.addSpacing(10)
        self.card_layout.addWidget(self.label)
        self.card_layout.addStretch(1)
        self.card_layout.addWidget(self.combo)
        
        self.vbox.addWidget(self.card)

        # Plugin Mode Card
        self.plugin_card = CardWidget(self)
        self.plugin_layout = QHBoxLayout(self.plugin_card)
        self.plugin_layout.setContentsMargins(20, 10, 20, 10)

        self.plugin_icon = IconWidget(FIF.ZIP_FOLDER)
        self.plugin_icon.setFixedSize(18, 18)
        
        self.plugin_label = BodyLabel("插件加载模式", self)
        
        self.plugin_combo = ComboBox(self)
        self.plugin_combo.addItems(["临时模式", "持久模式 (推荐)"])
        self.plugin_combo.setFixedWidth(150)
        self.plugin_combo.setToolTip("临时模式：退出后清理插件文件（更干净）\n持久模式：保留插件文件（启动更快，默认）")
        bind_label(self.plugin_label, self.plugin_combo, description="选择外部工具插件的解压加载模式")

        # Load plugin mode
        plugin_mode = config.get("app.plugin_mode", "persistent")
        if plugin_mode == "persistent":
            self.plugin_combo.setCurrentIndex(1)
        else:
            self.plugin_combo.setCurrentIndex(0)
            
        self.plugin_combo.currentIndexChanged.connect(self.on_plugin_mode_changed)

        self.plugin_layout.addWidget(self.plugin_icon)
        self.plugin_layout.addSpacing(10)
        self.plugin_layout.addWidget(self.plugin_label)
        
        # Add restart hint
        self.restart_hint = CaptionLabel("(需重启生效)", self)
        self.restart_hint.setTextColor(Colors.TEXT_MUTED_LIGHT, Colors.TEXT_MUTED_DARK)
        self.restart_hint.hide() # Initially hidden
        
        self.plugin_layout.addStretch(1)
        self.plugin_layout.addWidget(self.restart_hint)
        self.plugin_layout.addSpacing(5)
        self.plugin_layout.addWidget(self.plugin_combo)

        self.vbox.addWidget(self.plugin_card)

        # Notification Timing Card
        self._notification_timing_values = (
            NOTIFICATION_TIMING_EXTENDED,
            NOTIFICATION_TIMING_10X,
            NOTIFICATION_TIMING_PERSISTENT,
        )
        self.notification_card = CardWidget(self)
        self.notification_layout = QHBoxLayout(self.notification_card)
        self.notification_layout.setContentsMargins(20, 10, 20, 10)

        self.notification_icon = IconWidget(FIF.RINGER)
        self.notification_icon.setFixedSize(18, 18)

        self.notification_label = BodyLabel("通知显示时长", self)

        self.notification_combo = ComboBox(self)
        self.notification_combo.addItems([
            "延长默认时长 (6-8 秒)",
            "10 倍延长时长",
            "持久显示 (手动关闭)",
        ])
        self.notification_combo.setFixedWidth(180)
        self.notification_combo.setToolTip(
            "控制警告与完成提示横幅的自动关闭时长（错误提示始终持久显示直到手动关闭）"
        )
        bind_label(
            self.notification_label,
            self.notification_combo,
            description="选择警告与成功通知横幅的显示时长模式，更改立即生效",
        )

        timing_mode = config.get(NOTIFICATION_TIMING_CONFIG_KEY, NOTIFICATION_TIMING_EXTENDED)
        if timing_mode in self._notification_timing_values:
            self.notification_combo.setCurrentIndex(self._notification_timing_values.index(timing_mode))
        else:
            self.notification_combo.setCurrentIndex(0)

        self.notification_combo.currentIndexChanged.connect(self.on_notification_timing_changed)

        self.notification_layout.addWidget(self.notification_icon)
        self.notification_layout.addSpacing(10)
        self.notification_layout.addWidget(self.notification_label)
        self.notification_layout.addStretch(1)
        self.notification_layout.addWidget(self.notification_combo)

        self.vbox.addWidget(self.notification_card)

        # External Tools Section
        self._init_external_tools_section()

        self.vbox.addStretch(1)

    def _init_external_tools_section(self):
        """Initialize the external tools management section"""
        self.vbox.addSpacing(10)
        self.tools_title = SubtitleLabel("外部工具", self)
        self.vbox.addWidget(self.tools_title)
        
        # Container layout for tools
        self.tools_layout = QVBoxLayout()
        self.tools_layout.setSpacing(10)
        self.vbox.addLayout(self.tools_layout)

        # 安装/卸载中的 worker 必须持有到 finished（运行中的 QThread 被回收会崩进程）
        self._install_workers = []
        self._uninstall_workers = []
        self._tool_cards = {}
        self._refresh_generation = 0
        self._pending_focus_target = None

        self.refresh_tools_ui()

    @staticmethod
    def _widget_in_card(widget, card) -> bool:
        if widget is None or card is None:
            return False
        if sip.isdeleted(widget) or sip.isdeleted(card):
            return False
        return widget is card or card.isAncestorOf(widget)

    def _is_focus_in_retiring_card(self, widget) -> bool:
        if widget is None or sip.isdeleted(widget):
            return False
        current = widget
        while current is not None and not sip.isdeleted(current):
            if current.property(self._TOOL_CARD_RETIRING_PROP):
                return True
            if current is self:
                break
            current = current.parentWidget()
        return False

    def _capture_focused_tool_action(self, target_card=None):
        """若当前焦点位于工具卡片内，返回 (tool_name, action_key)，否则返回 None。"""
        focus_widget = QApplication.focusWidget()
        if focus_widget is None or sip.isdeleted(focus_widget):
            return None
        action_key = focus_widget.property(self._TOOL_ACTION_KEY_PROP)
        if target_card is not None:
            if self._widget_in_card(focus_widget, target_card):
                for tool_name, card in self._tool_cards.items():
                    if card is target_card:
                        return (tool_name, action_key)
            return None
        for tool_name, card in self._tool_cards.items():
            if self._widget_in_card(focus_widget, card):
                return (tool_name, action_key)
        return None

    def _restore_card_focus(self, card, action_key) -> bool:
        """将焦点恢复到 card 上匹配 action_key 的按钮，若不存在则回退到首个可用可聚焦按钮。"""
        if sip.isdeleted(self) or card is None or sip.isdeleted(card):
            return False
        buttons = [
            btn for btn in card.findChildren(QAbstractButton)
            if not sip.isdeleted(btn)
            and btn.isEnabled()
            and btn.focusPolicy() != Qt.FocusPolicy.NoFocus
        ]
        if not buttons:
            return False
        target_btn = None
        if action_key:
            for btn in buttons:
                if btn.property(self._TOOL_ACTION_KEY_PROP) == action_key:
                    target_btn = btn
                    break
        if target_btn is None:
            target_btn = buttons[0]
        target_btn.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    def refresh_tools_ui(self):
        """先展示准备态，再由后台逐项刷新组件状态。"""
        self._refresh_generation += 1
        generation = self._refresh_generation

        captured_focus = self._capture_focused_tool_action()
        if captured_focus is not None:
            self._pending_focus_target = captured_focus
        else:
            focus_widget = QApplication.focusWidget()
            if focus_widget is not None and not self._is_focus_in_retiring_card(focus_widget):
                self._pending_focus_target = None

        self._tool_cards.clear()
        # Clear existing items
        while self.tools_layout.count():
            item = self.tools_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.setProperty(self._TOOL_CARD_RETIRING_PROP, True)
                widget.deleteLater()
        
        manager = AppContainer().external_tool_manager
        for tool in manager.get_all():
            status = {key: getattr(tool, key) for key in ("name", "display_name", "features", "download_url")}
            status.update(installed=False, disabled=tool.is_disabled, checking=True)
            card = self._create_tool_card(status)
            self._tool_cards[tool.name] = card
            self.tools_layout.addWidget(card)

            # 禁用卡片在刷新时已同步构建操作按钮，若原焦点属于该卡片则立即恢复
            if (
                tool.is_disabled
                and self._pending_focus_target is not None
                and self._pending_focus_target[0] == tool.name
            ):
                focus_widget = QApplication.focusWidget()
                if focus_widget is None or self._is_focus_in_retiring_card(focus_widget):
                    if self._restore_card_focus(card, self._pending_focus_target[1]):
                        self._pending_focus_target = None
                else:
                    self._pending_focus_target = None

            def ready(result, name=tool.name, pending=status, request=generation):
                if request != self._refresh_generation or sip.isdeleted(self):
                    return
                old_card = self._tool_cards.get(name)
                if old_card is None or sip.isdeleted(old_card):
                    return

                focus_widget = QApplication.focusWidget()
                restore_action_key = None
                should_restore = False

                if self._widget_in_card(focus_widget, old_card):
                    should_restore = True
                    restore_action_key = focus_widget.property(self._TOOL_ACTION_KEY_PROP)
                elif self._pending_focus_target is not None and self._pending_focus_target[0] == name:
                    if focus_widget is None or self._is_focus_in_retiring_card(focus_widget):
                        should_restore = True
                        restore_action_key = self._pending_focus_target[1]
                    self._pending_focus_target = None

                index = self.tools_layout.indexOf(old_card)
                self.tools_layout.takeAt(index)
                old_card.setProperty(self._TOOL_CARD_RETIRING_PROP, True)
                old_card.deleteLater()
                resolved = result if result is not None else dict(pending, checking=False, error=True)
                new_card = self._create_tool_card(resolved)
                self._tool_cards[name] = new_card
                self.tools_layout.insertWidget(index, new_card)

                if should_restore:
                    self._restore_card_focus(new_card, restore_action_key)

                display_name = resolved.get("display_name", name)
                if resolved.get("disabled"):
                    status_summary, is_error = "已禁用", False
                elif resolved.get("error"):
                    status_summary, is_error = "检测失败，请重新检测", True
                elif resolved.get("installed"):
                    source = resolved.get("source", "system")
                    status_summary = "已就绪 (便携版)" if source == "portable" else "已就绪 (系统安装)"
                    is_error = False
                else:
                    status_summary, is_error = "未安装 (功能受限)", False
                announce_status(self, f"{display_name}：{status_summary}", assertive=is_error)

            tool.refresh_status_async(ready)

    def _create_tool_card(self, status):
        """Create a card widget for a tool"""
        card = CardWidget(self)
        card.setFixedHeight(100)  # 增加高度以容纳功能说明
        layout = QHBoxLayout(card)
        layout.setContentsMargins(20, 10, 20, 10)
        
        is_installed = status["installed"]
        is_disabled = status.get("disabled", False)
        
        # Status Icon
        if is_disabled:
            icon = FIF.CANCEL
            light_color, dark_color = Colors.TEXT_MUTED_LIGHT, Colors.TEXT_MUTED_DARK
            status_text = "已禁用"
        elif status.get("checking"):
            icon = FIF.SYNC
            light_color, dark_color = Colors.TEXT_MUTED_LIGHT, Colors.TEXT_MUTED_DARK
            status_text = "正在检测组件…"
        elif status.get("error"):
            icon = FIF.INFO
            light_color, dark_color = Colors.ERROR_LIGHT, Colors.ERROR_DARK
            status_text = "检测失败，请重新检测"
        elif is_installed:
            icon = FIF.ACCEPT
            light_color, dark_color = Colors.SUCCESS_LIGHT, Colors.SUCCESS_DARK
            source = status.get("source", "system")
            status_text = "已就绪 (便携版)" if source == "portable" else "已就绪 (系统安装)"
        else:
            icon = FIF.INFO
            light_color, dark_color = Colors.ERROR_LIGHT, Colors.ERROR_DARK
            status_text = "未安装 (功能受限)"

        icon_widget = IconWidget(icon)
        icon_widget.setFixedSize(18, 18)
        bind_theme_change(
            card,
            lambda iw=icon_widget, lc=light_color, dc=dark_color: iw.setStyleSheet(
                f"IconWidget {{ color: {Colors.resolve(lc, dc)}; }}"
            ),
        )
        
        layout.addWidget(icon_widget)
        layout.addSpacing(10)
        
        # Info Container
        info_layout = QVBoxLayout()
        info_layout.setSpacing(2)
        info_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        
        # Tool Name
        name_label = BodyLabel(status["display_name"], self)
        info_layout.addWidget(name_label)
        
        # Status Label
        status_label = CaptionLabel(status_text, self)
        status_label.setTextColor(light_color, dark_color)
        info_layout.addWidget(status_label)
        
        # Features Label (功能说明)
        if status.get("features"):
            features_label = CaptionLabel(f"💡 {status['features']}", self)
            features_label.setTextColor(Colors.TEXT_MUTED_LIGHT, Colors.TEXT_MUTED_DARK)
            info_layout.addWidget(features_label)
        
        layout.addLayout(info_layout)
        layout.addStretch(1)
        
        # Actions
        manager = AppContainer().external_tool_manager
        display_name = status["display_name"]

        if status.get("checking") and not is_disabled:
            layout.addWidget(BodyLabel("正在准备…", card))
        elif is_disabled:
            # Enable Button
            enable_btn = PushButton(FIF.RINGER, "启用", self)
            enable_btn.setProperty(self._TOOL_ACTION_KEY_PROP, "enable")
            apply_accessible_metadata(
                enable_btn,
                f"启用 {display_name}",
                f"启用外部工具 {display_name}",
            )
            enable_btn.clicked.connect(lambda: self._enable_tool(status["name"]))
            layout.addWidget(enable_btn)
        
        elif is_installed:
            # Uninstall Button (Only for portable)
            if status.get("source") == "portable":
                uninstall_btn = PushButton(FIF.DELETE, "卸载", self)
                uninstall_btn.setToolTip("删除便携版文件")
                uninstall_btn.setProperty(self._TOOL_ACTION_KEY_PROP, "uninstall")
                apply_accessible_metadata(
                    uninstall_btn,
                    f"卸载 {display_name}",
                    f"删除外部工具 {display_name} 的便携版文件",
                )
                # Red style for delete
                # uninstall_btn.setStyleSheet("PushButton { color: white; background-color: #C42B1C; border: 1px solid #C42B1C; }")
                uninstall_btn.clicked.connect(lambda: self._uninstall_tool(status["name"]))
                layout.addWidget(uninstall_btn)

            # Disable Button
            disable_btn = PushButton(FIF.CANCEL, "禁用", self)
            disable_btn.setProperty(self._TOOL_ACTION_KEY_PROP, "disable")
            apply_accessible_metadata(
                disable_btn,
                f"禁用 {display_name}",
                f"禁用外部工具 {display_name}",
            )
            disable_btn.clicked.connect(lambda: self._disable_tool(status["name"]))
            layout.addWidget(disable_btn)
            
        else:
            # Not Installed Actions
            open_libs_btn = PushButton(FIF.FOLDER, "打开目录", self)
            open_libs_btn.setToolTip("打开组件存放目录 (libs)")
            open_libs_btn.setProperty(self._TOOL_ACTION_KEY_PROP, "open_libs")
            apply_accessible_metadata(
                open_libs_btn,
                f"打开 {display_name} 组件目录",
                f"打开外部工具 {display_name} 的组件存放目录 (libs)",
            )
            open_libs_btn.clicked.connect(self._open_libs_folder)
            layout.addWidget(open_libs_btn)
            
            if status["download_url"]:
                download_btn = PushButton(FIF.DOWNLOAD, "下载", self)
                download_btn.setProperty(self._TOOL_ACTION_KEY_PROP, "download")
                apply_accessible_metadata(
                    download_btn,
                    f"下载 {display_name}",
                    f"打开外部工具 {display_name} 的官方下载页面",
                )
                download_btn.clicked.connect(lambda: self._open_download_url(status["download_url"]))
                layout.addWidget(download_btn)

            if self._manifest_entry(status["name"]):
                install_btn = PushButton(FIF.CLOUD_DOWNLOAD, "一键安装", self)
                install_btn.setToolTip("从官方地址下载并安装到 libs 便携目录")
                install_btn.setProperty(self._TOOL_ACTION_KEY_PROP, "install")
                apply_accessible_metadata(
                    install_btn,
                    f"一键安装 {display_name}",
                    f"从官方地址下载并安装外部工具 {display_name} 到 libs 便携目录",
                )
                install_btn.clicked.connect(
                    lambda: self._install_tool_async(status["name"])
                )
                layout.addWidget(install_btn)
            
            # Refresh Button (only useful when checking for installation)
            refresh_btn = ToolButton(FIF.SYNC, self)
            refresh_btn.setToolTip("重新检测")
            refresh_btn.setProperty(self._TOOL_ACTION_KEY_PROP, "refresh")
            apply_accessible_metadata(
                refresh_btn,
                f"重新检测 {display_name}",
                f"重新检测外部工具 {display_name} 的安装状态",
            )
            refresh_btn.clicked.connect(lambda: self._refresh_single_tool(status["name"]))
            layout.addWidget(refresh_btn)
        
        return card

    def _disable_tool(self, name):
        manager = AppContainer().external_tool_manager
        manager.disable_tool(name)
        self.refresh_tools_ui()

    def _enable_tool(self, name):
        manager = AppContainer().external_tool_manager
        manager.enable_tool(name)
        self.refresh_tools_ui()

    @staticmethod
    def _has_active_tool_worker(tool) -> bool:
        for attr in ("_install_worker", "_uninstall_worker"):
            worker = getattr(tool, attr, None)
            if worker is not None and worker.isRunning():
                return True
        return False

    def _uninstall_tool(self, name):
        from qfluentwidgets import MessageBox
        from core import task_registry
        from core.external_tools.base import _ToolUninstallWorker

        # 获取工具的显示名称
        manager = AppContainer().external_tool_manager
        tool = manager.get_tool(name)
        if tool is None or self._has_active_tool_worker(tool):
            return
        display_name = tool.display_name if tool else name
        card = self._tool_cards.get(name)
        captured_focus = self._capture_focused_tool_action(card) if card is not None else None

        # 显示确认对话框
        title = "确认卸载"
        content = f"确定要卸载便携版组件吗？\n\n这将删除 {display_name} 的便携版文件。"

        w = MessageBox(title, content, self)
        if not w.exec():
            return
        if sip.isdeleted(self) or task_registry.registry.closing:
            return
        if self._has_active_tool_worker(tool):
            return

        try:
            worker = _ToolUninstallWorker(manager, tool)
        except RuntimeError:
            return

        def _on_uninstall_finished(success):
            if sip.isdeleted(self) or task_registry.registry.closing:
                return
            if success:
                self.refresh_tools_ui()
            else:
                card = self._tool_cards.get(name)
                focus_widget = QApplication.focusWidget()
                restore_action_key = None
                should_restore = False
                if self._pending_focus_target is not None and self._pending_focus_target[0] == name:
                    if focus_widget is None or self._widget_in_card(focus_widget, card):
                        should_restore = True
                        restore_action_key = self._pending_focus_target[1]
                    self._pending_focus_target = None
                if card is not None and not sip.isdeleted(card):
                    card.setEnabled(True)
                # 卸载失败，显示错误提示
                error_box = MessageBox("卸载失败", f"无法卸载 {display_name}，请检查文件权限。", self)
                error_box.exec()
                if should_restore and not sip.isdeleted(self) and not task_registry.registry.closing:
                    current_focus = QApplication.focusWidget()
                    current_card = self._tool_cards.get(name)
                    if (
                        current_card is not None
                        and not sip.isdeleted(current_card)
                        and (current_focus is None or self._widget_in_card(current_focus, current_card))
                    ):
                        self._restore_card_focus(current_card, restore_action_key)

        def _cleanup():
            if worker in self._uninstall_workers:
                self._uninstall_workers.remove(worker)

        worker.signals.finished.connect(_on_uninstall_finished)
        # 持有到 finished：运行中的 QThread 被回收会崩进程
        self._uninstall_workers.append(worker)
        worker.finished.connect(_cleanup)
        worker.start()

        card = self._tool_cards.get(name)
        if captured_focus is not None:
            self._pending_focus_target = captured_focus
        if card is not None and not sip.isdeleted(card):
            card.setEnabled(False)

    def _refresh_single_tool(self, tool_name):
        """Refresh status for a single tool (reloads entire list for simplicity)"""
        # Ideally we would only update the specific card, but reloading all is safer/easier
        # First clear cache for the tool to force re-check
        manager = AppContainer().external_tool_manager
        tool = manager.get_tool(tool_name)
        if tool:
             tool.clear_cache()
             
        self.refresh_tools_ui()

    def _open_download_url(self, url):
        """Open download URL in browser"""
        webbrowser.open(url)

    @staticmethod
    def _manifest_entry(tool_name):
        """manifest 中该工具的条目（无则返回 None）——决定是否提供一键安装。"""
        from core.tools.package_store import PackageStore
        return PackageStore().read_manifest_entry(tool_name)

    def _install_tool_async(self, tool_name):
        """异步一键安装：下载+解压全程后台，完成后刷新卡片。

        进度写 InfoBar 的 contentLabel（跨线程信号排队回主线程）；
        失败不抛到界面，仅换错误提示，用户仍可用「下载」手动安装。
        """
        from core.external_tools.base import _ToolInstallWorker

        manager = AppContainer().external_tool_manager
        tool = manager.get_tool(tool_name)
        if tool is None or self._has_active_tool_worker(tool):
            return
        tool.clear_cache()

        entry = self._manifest_entry(tool_name)
        if not entry:
            notify_warning("无法一键安装", "manifest 中没有该组件的条目",
                            position=InfoBarPosition.TOP_RIGHT, parent=self)
            return
        hint = notify_info(
            f"正在安装 {tool.display_name}",
            f"从官方地址下载 {entry.get('version', '')}".strip(),
            duration=-1, position=InfoBarPosition.TOP_RIGHT, parent=self,
        )
        content = getattr(hint, "contentLabel", None)
        throttle_key = f"install:{tool_name}"
        clear_status_announce_throttle(self, throttle_key)

        def _on_progress(downloaded, total):
            if content is None:
                return
            text = (f"已下载 {downloaded / 1e6:.1f} MB" if total is None
                    else f"已下载 {downloaded / 1e6:.1f} / {total / 1e6:.1f} MB")
            percent = int(downloaded * 100 / total) if total and total > 0 else None
            set_status_text(
                content,
                text,
                target=self,
                assertive=False,
                throttle_sec=DEFAULT_STATUS_ANNOUNCE_INTERVAL_SEC,
                throttle_key=throttle_key,
                percent=percent,
                percent_step=DEFAULT_STATUS_ANNOUNCE_PERCENT_STEP,
            )

        def _finish(installed, _version):
            if sip.isdeleted(self):
                return
            clear_status_announce_throttle(self, throttle_key)
            if hint is not None and not sip.isdeleted(hint):
                hint.close()
            if installed:
                notify_success("安装完成", tool.display_name,
                                position=InfoBarPosition.TOP_RIGHT, parent=self)
            else:
                notify_error("安装失败", "下载或校验未通过，可改用「下载」手动安装",
                              position=InfoBarPosition.TOP_RIGHT, parent=self)
            self.refresh_tools_ui()

        worker = _ToolInstallWorker(tool)
        worker.signals.progress.connect(_on_progress)
        worker.signals.finished.connect(_finish)
        # 持有到 finished：运行中的 QThread 被回收会崩进程
        self._install_workers.append(worker)
        worker.finished.connect(lambda: self._install_workers.remove(worker))
        worker.start()
        card = self._tool_cards.get(tool_name)
        captured_focus = self._capture_focused_tool_action(card) if card is not None else None
        if captured_focus is not None:
            self._pending_focus_target = captured_focus
        if card is not None and not sip.isdeleted(card):
            card.setEnabled(False)

    def _open_libs_folder(self):
        """Open the libs folder"""
        libs_path = ExternalTool.get_libs_path()
        if not os.path.exists(libs_path):
            try:
                os.makedirs(libs_path)
            except:
                pass
        
        if os.path.exists(libs_path):
            # 使用 explorer.exe 打开文件夹，避免环境变量污染
            def do_open():
                if os.name == 'nt':
                    subprocess.Popen(['explorer', libs_path], shell=False)
                else:
                    from PyQt6.QtGui import QDesktopServices
                    from PyQt6.QtCore import QUrl
                    QDesktopServices.openUrl(QUrl.fromLocalFile(libs_path))
            QTimer.singleShot(100, do_open)

    def on_changed(self, index):
        if index == 0:
            setTheme(Theme.AUTO)
            ConfigLoader().set("app.theme_mode", "Auto")
        elif index == 1:
            setTheme(Theme.LIGHT)
            ConfigLoader().set("app.theme_mode", "Light")
        elif index == 2:
            setTheme(Theme.DARK)
            ConfigLoader().set("app.theme_mode", "Dark")

    def on_plugin_mode_changed(self, index):
        mode = "persistent" if index == 1 else "temporary"
        config_loader = ConfigLoader()
        config_loader.set("app.plugin_mode", mode)
        self.restart_hint.show()
        announce_status(self, "插件加载模式已更改，需重启生效", assertive=False)

    def on_notification_timing_changed(self, index):
        if 0 <= index < len(self._notification_timing_values):
            mode = self._notification_timing_values[index]
        else:
            mode = NOTIFICATION_TIMING_EXTENDED
        ConfigLoader().set(NOTIFICATION_TIMING_CONFIG_KEY, mode)
