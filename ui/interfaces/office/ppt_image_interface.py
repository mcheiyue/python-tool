import os
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QFileDialog
from PyQt6.QtGui import QFont
from PyQt6.QtCore import Qt, pyqtSignal
from qfluentwidgets import (SubtitleLabel, BodyLabel, CardWidget, ComboBox,
                            PushButton, PrimaryPushButton, TextEdit, LineEdit, 
                            FluentIcon as FIF)
from ui.widgets.notifications import (
    DEFAULT_STATUS_ANNOUNCE_INTERVAL_SEC,
    DEFAULT_STATUS_ANNOUNCE_PERCENT_STEP,
    announce_status,
    clear_status_announce_throttle,
    notify_success,
    notify_warning,
    set_status_text,
)

from core.features.office.ppt_image_exporter import PPTImageExporter
from ui.accessibility import apply_accessible_metadata, bind_label
from ui.widgets import DragDropListWidget
from ui.threads import WorkerThread, is_busy

class PPTImageInterface(QWidget):
    # 桥接信号：导出回调在工作线程触发，经此排队回主线程
    _log_bridged = pyqtSignal(str)
    _progress_bridged = pyqtSignal(int, int, str)
    _finished_bridged = pyqtSignal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("ppt_image_interface")
        self.exporter = PPTImageExporter()
        
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(30, 30, 30, 30)
        self.vbox.setSpacing(20)

        self.title = SubtitleLabel("PPT 转图片", self)
        self.desc = BodyLabel("将 PPT 幻灯片批量导出为图片 (PNG/JPG)", self)
        self.desc.setTextColor("#606060", "#d0d0d0")
        self.vbox.addWidget(self.title)
        self.vbox.addWidget(self.desc)

        # 设置区域
        self.settings_card = CardWidget(self)
        self.settings_layout = QGridLayout(self.settings_card)
        self.settings_layout.setContentsMargins(20, 20, 20, 20)
        self.settings_layout.setSpacing(15)

        # 输出格式选择
        self.format_label = BodyLabel("图片格式:", self)
        self.format_combo = ComboBox(self)
        self.format_combo.addItems(['PNG', 'JPG', 'BMP'])
        self.format_combo.setCurrentText('PNG')
        bind_label(self.format_label, self.format_combo, description="选择导出的图片格式")
        
        self.settings_layout.addWidget(self.format_label, 0, 0)
        self.settings_layout.addWidget(self.format_combo, 0, 1)
        self.settings_layout.setColumnStretch(2, 1) # 占位
        
        self.vbox.addWidget(self.settings_card)

        # 文件列表
        self.content_layout = QHBoxLayout()
        self.list_widget = DragDropListWidget(self)
        apply_accessible_metadata(self.list_widget, "待导出 PPT 文件列表", self.list_widget.placeholder_text)
        self.list_widget.files_dropped.connect(self.on_files_dropped)
        
        self.log_text = TextEdit(self)
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Consolas", 10))
        apply_accessible_metadata(self.log_text, "导出日志", "显示 PPT 转图片的处理日志")
        
        self.content_layout.addWidget(self.list_widget, 6)
        self.content_layout.addWidget(self.log_text, 4)
        self.vbox.addLayout(self.content_layout)

        # 底部区域
        self.bottom_layout = QHBoxLayout()
        
        self.out_label = BodyLabel("输出目录:", self)
        self.out_edit = LineEdit(self)
        bind_label(self.out_label, self.out_edit, description="指定导出的图片保存目录")
        self.browse_btn = PushButton(FIF.FOLDER, "浏览", self)
        self.browse_btn.clicked.connect(self.browse_output)
        
        self.add_btn = PushButton(FIF.ADD, "添加 PPT", self)
        self.add_btn.clicked.connect(self.add_files)
        self.clear_btn = PushButton(FIF.DELETE, "清空", self)
        self.clear_btn.clicked.connect(self.clear_files)
        
        self.start_btn = PrimaryPushButton(FIF.PLAY, "开始转换", self)
        self.start_btn.clicked.connect(self.start_export)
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
        
        # 连接信号
        self._log_bridged.connect(self.log_text.append)
        self._finished_bridged.connect(self.on_finished)
        self._progress_bridged.connect(self.update_progress)

    def add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, 
            "选择 PPT 文件", 
            "", 
            "PowerPoint (*.ppt *.pptx)"
        )
        if paths: self.on_files_dropped(paths)

    def on_files_dropped(self, paths):
        self.list_widget.add_files(paths, extensions=('.ppt', '.pptx'))
        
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
        self.list_widget.clear()
        self.log_text.clear()
        self.check_state()

    def check_state(self):
        self.start_btn.setEnabled(not is_busy(self) and self.list_widget.count() > 0 and bool(self.out_edit.text()))

    def start_export(self):
        out_dir = self.out_edit.text()
        files = self.list_widget.get_files()
        if not files or not out_dir: return
        
        self.start_btn.setEnabled(False)
        self.log_text.clear()
        clear_status_announce_throttle(self, "export_progress")
        announce_status(self, f"开始导出 {len(files)} 个 PPT 文件...", assertive=False)
        
        fmt = self.format_combo.currentText()
        
        self.thread = WorkerThread(
            self.exporter.export, files, out_dir, fmt,
            on_log=self._log_bridged.emit,
            on_progress=self._progress_bridged.emit,
            on_finished=self._finished_bridged.emit,
        )
        self.thread.error.connect(lambda msg: self.on_finished(0, 1))
        self.thread.start()

    def update_progress(self, curr, total, msg):
        text = f"处理中... {curr}/{total}"
        percent = int(curr * 100 / total) if total > 0 else None
        set_status_text(
            self.start_btn,
            text,
            target=self,
            assertive=False,
            throttle_sec=DEFAULT_STATUS_ANNOUNCE_INTERVAL_SEC,
            throttle_key="export_progress",
            percent=percent,
            percent_step=DEFAULT_STATUS_ANNOUNCE_PERCENT_STEP,
        )

    def on_finished(self, success, fail):
        clear_status_announce_throttle(self, "export_progress")
        self.start_btn.setEnabled(True)
        self.start_btn.setText("开始转换")
        if fail > 0: notify_warning("完成", f"成功 {success}, 失败 {fail}", parent=self)
        else: notify_success("完成", f"成功处理 {success} 个文件", parent=self)
