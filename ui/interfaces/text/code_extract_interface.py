from collections import deque
import os
import threading
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QGridLayout, QFileDialog
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from qfluentwidgets import (SubtitleLabel, BodyLabel, CardWidget, PushButton, 
                            PrimaryPushButton, TextEdit, LineEdit, 
                            FluentIcon as FIF)
from ui.widgets.notifications import notify_error, notify_success

from core.features.text.code_extractor import CodeExtractor
from ui.accessibility import apply_accessible_metadata, bind_label
from ui.threads import WorkerThread

class CodeExtractInterface(QWidget):
    MAX_LOG_BLOCKS = 2000
    LOG_FLUSH_INTERVAL_MS = 80

    # 桥接信号：WorkerThread 回调在工作线程触发，经此排队回主线程
    _finished_bridged = pyqtSignal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("code_extract_interface")
        self.extractor = CodeExtractor()

        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(30, 30, 30, 30)
        self.vbox.setSpacing(20)

        self.title = SubtitleLabel("代码提取工具", self)
        self.desc = BodyLabel("遍历目录提取代码文件内容到单个 TXT/Markdown，便于分析", self)
        self.desc.setTextColor("#606060", "#d0d0d0")
        self.vbox.addWidget(self.title)
        self.vbox.addWidget(self.desc)

        self.card = CardWidget(self)
        self.card_layout = QGridLayout(self.card)
        self.card_layout.setContentsMargins(20, 20, 20, 20)
        self.card_layout.setSpacing(15)

        # 根目录
        self.dir_label = BodyLabel("项目根目录:", self)
        self.dir_edit = LineEdit(self)
        bind_label(self.dir_label, self.dir_edit, description="选择要遍历提取代码的项目根目录")
        self.dir_btn = PushButton(FIF.FOLDER, "浏览", self)
        apply_accessible_metadata(self.dir_btn, "浏览项目根目录", "选择要遍历提取代码的项目根目录")
        self.dir_btn.clicked.connect(self.browse_dir)

        # 扩展名
        self.ext_label = BodyLabel("文件扩展名:", self)
        self.ext_edit = LineEdit(self)
        self.ext_edit.setPlaceholderText("例如: .py, .java, .cpp (逗号分隔)")
        self.ext_edit.setText(".py, .java, .c, .cpp, .h, .js, .ts, .html, .css") # 默认
        bind_label(self.ext_label, self.ext_edit, description="输入需要提取的文件扩展名，以逗号分隔")

        # 输出文件
        self.out_label = BodyLabel("保存到文件:", self)
        self.out_edit = LineEdit(self)
        bind_label(self.out_label, self.out_edit, description="指定代码提取结果的保存文件路径")
        self.out_btn = PushButton(FIF.SAVE, "浏览", self)
        apply_accessible_metadata(self.out_btn, "浏览保存文件", "选择代码提取结果的保存文件路径")
        self.out_btn.clicked.connect(self.browse_output)

        self.card_layout.addWidget(self.dir_label, 0, 0)
        self.card_layout.addWidget(self.dir_edit, 0, 1)
        self.card_layout.addWidget(self.dir_btn, 0, 2)
        
        self.card_layout.addWidget(self.ext_label, 1, 0)
        self.card_layout.addWidget(self.ext_edit, 1, 1)
        
        self.card_layout.addWidget(self.out_label, 2, 0)
        self.card_layout.addWidget(self.out_edit, 2, 1)
        self.card_layout.addWidget(self.out_btn, 2, 2)

        self.vbox.addWidget(self.card)

        # 日志
        self.log_text = TextEdit(self)
        self.log_text.setReadOnly(True)
        self.log_text.document().setMaximumBlockCount(self.MAX_LOG_BLOCKS)
        apply_accessible_metadata(self.log_text, "提取日志", "显示代码提取的处理日志")
        self.vbox.addWidget(self.log_text)

        self._log_lock = threading.Lock()
        self._pending_logs = deque(maxlen=self.MAX_LOG_BLOCKS)
        self._log_timer = QTimer(self)
        self._log_timer.setInterval(self.LOG_FLUSH_INTERVAL_MS)
        self._log_timer.timeout.connect(self._flush_logs)

        self._finished_bridged.connect(self.on_finished)

        # 按钮
        self.start_btn = PrimaryPushButton(FIF.PLAY, "开始提取", self)
        self.start_btn.clicked.connect(self.start_extract)
        self.vbox.addWidget(self.start_btn, 0, Qt.AlignmentFlag.AlignRight)

        self.thread = None

    def browse_dir(self):
        path = QFileDialog.getExistingDirectory(self, "选择项目根目录")
        if path:
            self.dir_edit.setText(path)
            # 自动生成输出路径建议
            if not self.out_edit.text():
                self.out_edit.setText(os.path.join(path, "project_code.txt"))

    def browse_output(self):
        path, _ = QFileDialog.getSaveFileName(self, "保存提取结果", "project_code.txt", "Text (*.txt)")
        if path:
            self.out_edit.setText(path)

    def _enqueue_log(self, msg):
        with self._log_lock:
            self._pending_logs.append(str(msg))

    def _flush_logs(self):
        with self._log_lock:
            if not self._pending_logs:
                return
            batch = list(self._pending_logs)
            self._pending_logs.clear()
        self.log_text.append("\n".join(batch))

    def start_extract(self):
        root = self.dir_edit.text()
        exts_str = self.ext_edit.text()
        out = self.out_edit.text()

        if not root or not os.path.exists(root):
            notify_error("错误", "无效的根目录", parent=self)
            return
        if not out:
            notify_error("错误", "请指定输出文件路径", parent=self)
            return

        exts = [e.strip() for e in exts_str.split(',') if e.strip()]
        if not exts:
            notify_error("错误", "扩展名不能为空，如 .py,.c", parent=self)
            return

        self.start_btn.setEnabled(False)
        self.log_text.clear()
        with self._log_lock:
            self._pending_logs.clear()
        self._log_timer.start()
        self.thread = WorkerThread(
            self.extractor.extract, root, exts, out,
            on_log=self._enqueue_log,
            on_finished=self._finished_bridged.emit,
        )
        self.thread.error.connect(lambda msg: self.on_finished(False, msg))
        self.thread.start()

    def on_finished(self, success, msg):
        self._log_timer.stop()
        self._flush_logs()
        self.start_btn.setEnabled(True)
        if success:
            notify_success("完成", msg, parent=self)
        else:
            notify_error("错误", msg, parent=self)
