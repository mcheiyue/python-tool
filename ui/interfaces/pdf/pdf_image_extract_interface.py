import os
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QFileDialog
from PyQt6.QtGui import QFont
from PyQt6.QtCore import Qt, pyqtSignal
from qfluentwidgets import (SubtitleLabel, BodyLabel, PrimaryPushButton, PushButton,
                            TextEdit, LineEdit, FluentIcon as FIF)
from ui.widgets.notifications import notify_success, notify_warning

from core.features.pdf.pdf_image_extractor import PDFImageExtractor
from core.operation_result import OperationStatus
from ui.accessibility import apply_accessible_metadata, bind_label
from ui.widgets import DragDropListWidget, CancellableProgressWidget
from ui.threads import WorkerThread, is_busy

class PDFImageExtractInterface(QWidget):
    # 桥接信号：提取回调在工作线程触发，经此排队回主线程
    _log_bridged = pyqtSignal(str)
    _progress_bridged = pyqtSignal(int, int, str)

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("pdf_img_extract_interface")
        self.extractor = PDFImageExtractor()
        
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(30, 30, 30, 30)
        self.vbox.setSpacing(20)

        self.title = SubtitleLabel("PDF 图片提取", self)
        self.desc = BodyLabel("批量从 PDF 文件中提取所有嵌入的图片资源", self)
        self.desc.setTextColor("#606060", "#d0d0d0")
        self.vbox.addWidget(self.title)
        self.vbox.addWidget(self.desc)

        # 文件列表
        self.content_layout = QHBoxLayout()
        self.list_widget = DragDropListWidget(self)
        apply_accessible_metadata(self.list_widget, "待提取 PDF 文件列表", self.list_widget.placeholder_text)
        self.list_widget.files_dropped.connect(self.on_files_dropped)
        
        self.log_text = TextEdit(self)
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Consolas", 10))
        apply_accessible_metadata(self.log_text, "提取日志", "显示 PDF 图片提取的处理日志")
        
        self.content_layout.addWidget(self.list_widget, 6)
        self.content_layout.addWidget(self.log_text, 4)
        self.vbox.addLayout(self.content_layout)

        # 进度条
        self.progress = CancellableProgressWidget(self)
        self.progress.cancel_clicked.connect(self.on_cancel_task)
        self.progress.hide()
        self.vbox.addWidget(self.progress)
        
        # 底部
        self.bottom_layout = QHBoxLayout()
        self.out_label = BodyLabel("输出目录:", self)
        self.out_edit = LineEdit(self)
        bind_label(self.out_label, self.out_edit, description="指定提取图片的保存目录")
        self.browse_btn = PushButton(FIF.FOLDER, "浏览", self)
        self.browse_btn.clicked.connect(self.browse_output)
        
        self.add_btn = PushButton(FIF.ADD, "添加 PDF", self)
        self.add_btn.clicked.connect(self.add_files)
        self.clear_btn = PushButton(FIF.DELETE, "清空", self)
        self.clear_btn.clicked.connect(self.clear_files)
        
        self.start_btn = PrimaryPushButton(FIF.PLAY, "开始提取", self)
        self.start_btn.clicked.connect(self.start_extract)
        self.start_btn.setEnabled(False)

        self.bottom_layout.addWidget(self.out_label)
        self.bottom_layout.addWidget(self.out_edit)
        self.bottom_layout.addWidget(self.browse_btn)
        self.bottom_layout.addSpacing(20)
        self.bottom_layout.addWidget(self.add_btn)
        self.bottom_layout.addWidget(self.clear_btn)
        self.bottom_layout.addWidget(self.start_btn)
        
        self.vbox.addLayout(self.bottom_layout)

        self.thread = None
        self._log_bridged.connect(self.log_text.append)
        self._progress_bridged.connect(self.update_progress)
        self.out_edit.textChanged.connect(self.check_state)

    def add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择 PDF", "", "PDF (*.pdf)")
        if paths: self.on_files_dropped(paths)

    def on_files_dropped(self, paths):
        if is_busy(self): return
        self.list_widget.add_files(paths, extensions=('.pdf',))
        
        if self.list_widget.count() > 0 and not self.out_edit.text():
            first_path = self.list_widget.item(0).data(Qt.ItemDataRole.UserRole)
            if first_path:
                self.out_edit.setText(os.path.dirname(first_path))
        self.check_state()

    def browse_output(self):
        path = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if path:
            self.out_edit.setText(path)
            self.check_state()

    def clear_files(self):
        if is_busy(self): return
        self.list_widget.clear()
        self.log_text.clear()
        self.check_state()

    def check_state(self):
        self.start_btn.setEnabled(not is_busy(self) and self.list_widget.count() > 0 and bool(self.out_edit.text()))
    
    def on_cancel_task(self):
        """处理取消任务请求"""
        if self.thread and self.thread.isRunning():
            self.log_text.append("用户请求取消任务...")
            self.thread.cancel()

    def start_extract(self):
        if is_busy(self): return
        out_dir = self.out_edit.text()
        files = self.list_widget.get_files()
        if not files or not out_dir: return
        
        self.start_btn.setEnabled(False)
        for control in (self.list_widget, self.add_btn, self.clear_btn, self.out_edit, self.browse_btn):
            control.setEnabled(False)
        self.log_text.clear()
        self.progress.start(len(files))
        self.progress.show()
        
        thread = WorkerThread(
            self.extractor.extract, files, out_dir,
            on_log=self._log_bridged.emit,
            on_progress=self._progress_bridged.emit,
            should_cancel=lambda: thread.is_cancelled,
        )
        self.thread = thread
        self.thread.finished.connect(self._on_result)
        self.thread.error.connect(lambda msg: self.on_finished(0, 1))
        self.thread.cancelled.connect(self.on_cancelled)
        self.thread.start()

    def on_cancelled(self):
        self.on_finished(0, 0, cancelled=True)

    def _on_result(self, result):
        if result.status is OperationStatus.CANCELLED:
            self.on_cancelled()
        else:
            self.on_finished(result.succeeded, result.failed)

    def update_progress(self, curr, total, msg):
        self.progress.update_progress(curr, total, msg)
        self.start_btn.setText(f"处理中... {curr}/{total}")

    def on_finished(self, success, fail, *, cancelled=False):
        self.check_state()
        for control in (self.list_widget, self.add_btn, self.clear_btn, self.out_edit, self.browse_btn):
            control.setEnabled(True)
        self.start_btn.setText("开始提取")
        
        # 检查是否被取消
        if cancelled:
            self.progress.set_complete(success=False, cancelled=True)
            notify_warning("已取消", "提取任务已取消", parent=self)
        else:
            self.progress.set_complete(success=fail == 0, cancelled=False)
            if fail > 0: notify_warning("完成", f"成功 {success}, 失败 {fail}", parent=self)
            else: notify_success("完成", f"成功处理 {success} 个文件", parent=self)
