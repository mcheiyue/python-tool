import os
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QGridLayout, QFileDialog
from PyQt6.QtGui import QFont
from PyQt6.QtCore import Qt, pyqtSignal
from qfluentwidgets import (SubtitleLabel, BodyLabel, CardWidget, PushButton,
                            PrimaryPushButton, TextEdit, LineEdit,
                            FluentIcon as FIF)
from ui.widgets.notifications import notify_error, notify_success, notify_warning

from core.features.pdf.pdf_splitter import PDFSplitter
from core.operation_result import OperationStatus
from ui.threads import WorkerThread, is_busy
from ui.widgets import CancellableProgressWidget
from ui.accessibility import apply_accessible_metadata, bind_label
from ui.design_system import Margins, Spacing

class PDFSplitInterface(QWidget):
    # 桥接信号：拆分回调在工作线程触发，经此排队回主线程
    _log_bridged = pyqtSignal(str)
    _progress_bridged = pyqtSignal(int, int, str)

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("pdf_split_interface")
        self.splitter = PDFSplitter()
        
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(*Margins.PAGE)
        self.vbox.setSpacing(Spacing.LG)

        self.title = SubtitleLabel("PDF 拆分/提取", self)
        self.desc = BodyLabel("按范围拆分 PDF 或提取页面（如 1-5, 8, 10-end）。同名文件仅在写入成功后替换。", self)
        self.desc.setWordWrap(True)
        self.desc.setTextColor("#606060", "#d0d0d0")
        self.vbox.addWidget(self.title)
        self.vbox.addWidget(self.desc)

        # 输入区域
        self.card = CardWidget(self)
        self.card_layout = QGridLayout(self.card)
        self.card_layout.setContentsMargins(*Margins.CARD)
        self.card_layout.setSpacing(Spacing.MD)

        self.file_label = BodyLabel("源文件:", self)
        self.file_edit = LineEdit(self)
        self.file_edit.setPlaceholderText("请选择 PDF 文件...")
        bind_label(self.file_label, self.file_edit, description="选择要拆分的源 PDF 文件")
        self.file_btn = PushButton(FIF.FOLDER, "浏览", self)
        apply_accessible_metadata(self.file_btn, "浏览源文件", "选择要拆分的源 PDF 文件")
        self.file_btn.clicked.connect(self.browse_file)

        self.range_label = BodyLabel("页码范围:", self)
        self.range_edit = LineEdit(self)
        self.range_edit.setPlaceholderText("示例: 1-5, 8, 10-15 (逗号分隔)")
        bind_label(self.range_label, self.range_edit, description="输入页码范围，例如 1-5, 8, 10-15")
        
        self.out_label = BodyLabel("输出目录:", self)
        self.out_edit = LineEdit(self)
        bind_label(self.out_label, self.out_edit, description="指定拆分后 PDF 文件的保存目录")
        self.out_btn = PushButton(FIF.FOLDER, "浏览", self)
        apply_accessible_metadata(self.out_btn, "浏览输出目录", "选择拆分后 PDF 文件的保存目录")
        self.out_btn.clicked.connect(self.browse_output)

        self.card_layout.addWidget(self.file_label, 0, 0)
        self.card_layout.addWidget(self.file_edit, 0, 1)
        self.card_layout.addWidget(self.file_btn, 0, 2)
        
        self.card_layout.addWidget(self.range_label, 1, 0)
        self.card_layout.addWidget(self.range_edit, 1, 1, 1, 2)
        
        self.card_layout.addWidget(self.out_label, 2, 0)
        self.card_layout.addWidget(self.out_edit, 2, 1)
        self.card_layout.addWidget(self.out_btn, 2, 2)

        self.vbox.addWidget(self.card)

        # 日志
        self.log_text = TextEdit(self)
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Consolas", 10))
        apply_accessible_metadata(self.log_text, "拆分日志", "显示 PDF 拆分的处理日志")
        self.vbox.addWidget(self.log_text)

        # 进度条
        self.progress = CancellableProgressWidget(self)
        self.progress.cancel_clicked.connect(self.on_cancel_task)
        self.progress.hide()
        self.vbox.addWidget(self.progress)

        # 按钮
        self.start_btn = PrimaryPushButton(FIF.PLAY, "开始拆分", self)
        self.start_btn.clicked.connect(self.start_split)
        self.start_btn.setEnabled(False)
        self.vbox.addWidget(self.start_btn, 0, Qt.AlignmentFlag.AlignRight)

        self.thread = None
        self._log_bridged.connect(self.log_text.append)
        self._progress_bridged.connect(self.update_progress)
        self.file_edit.textChanged.connect(self.check_state)
        self.out_edit.textChanged.connect(self.check_state)

    def browse_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 PDF", "", "PDF (*.pdf)")
        if path:
            self.file_edit.setText(path)
            if not self.out_edit.text():
                self.out_edit.setText(os.path.dirname(path))
            self.check_state()

    def browse_output(self):
        path = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if path:
            self.out_edit.setText(path)
            self.check_state()

    def check_state(self):
        self.start_btn.setEnabled(
            not is_busy(self) and
            bool(self.file_edit.text()) and
            bool(self.out_edit.text())
        )

    def on_cancel_task(self):
        """处理取消任务请求"""
        if self.thread and self.thread.isRunning():
            self.log_text.append("用户请求取消任务...")
            self.thread.cancel()
    
    def start_split(self):
        if is_busy(self): return
        file_path = self.file_edit.text()
        ranges = self.range_edit.text()
        output_dir = self.out_edit.text()
        
        if not ranges:
            notify_error("错误", "请输入页码范围", parent=self)
            return

        self.start_btn.setEnabled(False)
        self.card.setEnabled(False)
        self.log_text.clear()
        self.progress.start(100)  # 拆分任务数量未知，使用默认值
        self.progress.show()
        
        thread = WorkerThread(
            self.splitter.split, file_path, ranges, output_dir,
            on_log=self._log_bridged.emit,
            on_progress=self._progress_bridged.emit,
            should_cancel=lambda: thread.is_cancelled,
        )
        self.thread = thread
        self.thread.finished.connect(self._on_result)
        self.thread.error.connect(lambda msg: self.on_finished(False, msg))
        self.thread.cancelled.connect(self.on_cancelled)
        self.thread.start()

    def on_cancelled(self):
        self.on_finished(False, "拆分任务已取消", cancelled=True)

    def _on_result(self, result):
        if result.status is OperationStatus.CANCELLED:
            self.on_cancelled()
        else:
            self.on_finished(result.ok, result.message)

    def update_progress(self, curr, total, msg):
        self.progress.update_progress(curr, total, msg)
        self.start_btn.setText(f"处理中... {curr}/{total}")

    def on_finished(self, success, msg, *, cancelled=False):
        self.check_state()
        self.card.setEnabled(True)
        self.start_btn.setText("开始拆分")
        
        # 检查是否被取消
        if cancelled:
            self.progress.set_complete(success=False, cancelled=True)
            notify_warning("已取消", "拆分任务已取消", parent=self)
        else:
            self.progress.set_complete(success=success, cancelled=False)
            if success:
                notify_success("完成", msg, parent=self)
            else:
                notify_error("错误", msg, parent=self)
