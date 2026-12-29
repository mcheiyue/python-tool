import os
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QFileDialog, QApplication
from PyQt6.QtGui import QFont
from qfluentwidgets import (SubtitleLabel, BodyLabel, CardWidget, PushButton,
                            PrimaryPushButton, TextEdit,
                            LineEdit, ComboBox, FluentIcon as FIF)
from ui.widgets.notifications import notify_error, notify_success, notify_warning

from core.engines.pdf.ghostscript import GhostscriptCompressor
from app.container import AppContainer
from ui.widgets import DragDropListWidget, CancellableProgressWidget, ExternalToolStatusBar
from ui.threads import WorkerThread, is_busy
from ui.accessibility import apply_accessible_metadata, bind_label
from ui.design_system import Margins, Spacing

class PDFCompressInterface(QWidget):
    def __init__(self, parent=None, container=None):
        super().__init__(parent=parent)
        self.container = container
        self.setObjectName("pdf_compress_interface")
        
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(*Margins.PAGE)
        self.vbox.setSpacing(Spacing.LG)

        self.title = SubtitleLabel("PDF 压缩工具", self)
        self.desc = BodyLabel("使用 Ghostscript 压缩 PDF 文件体积", self)
        self.desc.setTextColor("#606060", "#d0d0d0")
        self.vbox.addWidget(self.title)
        self.vbox.addWidget(self.desc)

        # 设置区域
        self.settings_card = CardWidget(self)
        self.settings_layout = QVBoxLayout(self.settings_card)
        self.settings_layout.setContentsMargins(*Margins.CARD)

        # 获取工具
        self.gs_tool = AppContainer().external_tool_manager.get_tool("ghostscript")

        # 状态指示行
        self.status_bar = ExternalToolStatusBar("Ghostscript", lambda: self.gs_tool, self)

        # 质量选择行
        self.quality_layout = QHBoxLayout()
        self.quality_label = BodyLabel("压缩质量:", self)
        self.quality_combo = ComboBox(self)
        self.quality_combo.addItems(['/screen (屏幕 - 最小)', '/ebook (电子书 - 中等)', '/printer (打印 - 较高)', '/prepress (印前 - 最高)', '/default (默认)'])
        self.quality_combo.setCurrentIndex(2) # 默认 printer
        bind_label(self.quality_label, self.quality_combo, description="选择 Ghostscript PDF 压缩质量预设")
        self.quality_layout.addWidget(self.quality_label)
        self.quality_layout.addWidget(self.quality_combo)
        self.quality_layout.addStretch(1)

        self.settings_layout.addWidget(self.status_bar)
        self.settings_layout.addSpacing(15) # 增加间距
        self.settings_layout.addLayout(self.quality_layout)
        
        self.vbox.addWidget(self.settings_card)

        # 工具栏
        self.toolbar = QHBoxLayout()
        self.add_btn = PrimaryPushButton(FIF.ADD, "添加文件", self)
        self.add_btn.clicked.connect(self.add_files)
        self.clear_btn = PushButton(FIF.DELETE, "清空", self)
        self.clear_btn.clicked.connect(self.clear_files)
        self.toolbar.addWidget(self.add_btn)
        self.toolbar.addWidget(self.clear_btn)
        self.toolbar.addStretch(1)
        self.vbox.addLayout(self.toolbar)

        # 列表与日志
        self.content_layout = QHBoxLayout()
        self.list_widget = DragDropListWidget(self)
        apply_accessible_metadata(self.list_widget, "待压缩 PDF 文件列表", self.list_widget.placeholder_text)
        self.list_widget.files_dropped.connect(self.on_files_dropped)
        
        self.log_text = TextEdit(self)
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Consolas", 10))
        apply_accessible_metadata(self.log_text, "压缩日志", "显示 PDF 压缩的处理日志")
        
        self.content_layout.addWidget(self.list_widget, 6)
        self.content_layout.addWidget(self.log_text, 4)
        self.vbox.addLayout(self.content_layout)

        # 底部
        self.bottom_layout = QHBoxLayout()
        self.progress = CancellableProgressWidget(self)
        self.progress.cancel_clicked.connect(self.on_cancel_task)
        self.progress.hide()
        
        self.start_btn = PrimaryPushButton(FIF.PLAY, "开始压缩", self)
        self.start_btn.clicked.connect(self.start_compression)
        self.start_btn.setEnabled(False)

        self.bottom_layout.addWidget(self.progress, 1)
        self.bottom_layout.addSpacing(20)
        self.bottom_layout.addWidget(self.start_btn)
        self.vbox.addLayout(self.bottom_layout)

        # 初始化
        # 使用新的引擎
        self.compressor = GhostscriptCompressor()
        self.thread = None
        self.status_bar.availability_changed.connect(self.check_state)
        
        self.compressor.log.connect(self.append_log)
        self.compressor.progress.connect(self.update_progress)
        self.compressor.finished.connect(self.on_finished)
        
        # 初始检查
        self.check_gs_status()

    @property
    def status_label(self):
        return self.status_bar.status_label

    @property
    def _gs_available(self) -> bool:
        return self.status_bar.is_available

    @_gs_available.setter
    def _gs_available(self, value: bool):
        self.status_bar.is_available = value

    def check_gs_status(self):
        """异步检测 GS 状态：解压/版本探测可达秒级，不能卡住 UI 线程"""
        self.status_bar.refresh_status()

    def open_settings(self):
        """跳转到设置页面"""
        self.status_bar.open_settings()

    def add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择 PDF", "", "PDF (*.pdf)")
        if paths: self.on_files_dropped(paths)

    def on_files_dropped(self, paths):
        self.list_widget.add_files(paths, extensions=('.pdf',))
        self.check_state()

    def clear_files(self):
        self.list_widget.clear()
        self.log_text.clear()
        self.check_state()

    def check_state(self):
        has_files = self.list_widget.count() > 0
        self.start_btn.setEnabled(not is_busy(self) and has_files and self._gs_available)

    def append_log(self, text):
        self.log_text.append(text)
        self.log_text.verticalScrollBar().setValue(self.log_text.verticalScrollBar().maximum())

    def update_progress(self, curr, total, msg):
        self.progress.update_progress(curr, total, msg)
        self.start_btn.setText(f"处理中... ({curr}/{total})")
    
    def on_cancel_task(self):
        """处理取消任务请求"""
        if self.thread and self.thread.isRunning():
            self.append_log("用户请求取消任务...")
            self.thread.cancel()
            # 线程会自然结束，在 on_finished 中处理取消状态

    def start_compression(self):
        # UI 状态先在主线程读齐，避免异步回调时控件已被改
        quality = self.quality_combo.currentText().split(' ')[0]
        files = self.list_widget.get_files()
        file_count = len(files)

        self.start_btn.setEnabled(False)

        def _ready(status, is_ready):
            gs_path = (status or {}).get("path") if is_ready else None
            if not gs_path or not os.path.exists(gs_path):
                notify_error("错误", "无法找到 Ghostscript 可执行文件", parent=self)
                self.check_gs_status()  # Re-check
                return

            self.progress.start(file_count)
            self.progress.show()

            self.thread = WorkerThread(
                self.compressor.compress, files, quality, gs_path=gs_path
            )
            self.thread.start()

        self.status_bar.verify_ready(_ready)
        
    def showEvent(self, event):
        """界面显示时刷新状态"""
        self.check_gs_status()
        super().showEvent(event)

    def closeEvent(self, event):
        """关闭时使尚未返回的异步状态回调失效"""
        self.status_bar.invalidate()
        super().closeEvent(event)

    def on_finished(self, success, fail):
        self.start_btn.setEnabled(True)
        self.start_btn.setText("开始压缩")
        
        # 检查是否被取消
        if self.progress.is_cancelled:
            self.progress.set_complete(success=False)
            notify_warning("已取消", "压缩任务已取消", parent=self)
        else:
            self.progress.set_complete(success=fail == 0)
            if fail > 0: notify_warning("完成", f"成功 {success}, 失败 {fail}", parent=self)
            else: notify_success("完成", f"成功 {success}, 失败 {fail}", parent=self)
