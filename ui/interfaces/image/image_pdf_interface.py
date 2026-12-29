import os
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QFileDialog, QButtonGroup
from PyQt6.QtGui import QFont
from PyQt6.QtCore import Qt, pyqtSignal
from qfluentwidgets import (SubtitleLabel, BodyLabel, CardWidget, RadioButton,
                            PushButton, PrimaryPushButton, TextEdit, 
                            FluentIcon as FIF)
from ui.widgets.notifications import notify_error, notify_success

from core.features.pdf.image_to_pdf_converter import ImageToPdfConverter
from ui.accessibility import apply_accessible_metadata, bind_label
from ui.widgets import DragDropListWidget
from ui.threads import WorkerThread, is_busy

class ImagePdfInterface(QWidget):
    # 桥接信号：转换回调在工作线程触发，经此排队回主线程
    _log_bridged = pyqtSignal(str)
    _finished_bridged = pyqtSignal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("image_pdf_interface")
        self.converter = ImageToPdfConverter()
        
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(30, 30, 30, 30)
        self.vbox.setSpacing(20)

        self.title = SubtitleLabel("图片转 PDF", self)
        self.desc = BodyLabel("将多张图片合并为一个 PDF，或批量将图片转换为 PDF", self)
        self.desc.setTextColor("#606060", "#d0d0d0")
        self.vbox.addWidget(self.title)
        self.vbox.addWidget(self.desc)

        # 设置区域
        self.settings_card = CardWidget(self)
        self.settings_layout = QGridLayout(self.settings_card)
        self.settings_layout.setContentsMargins(20, 20, 20, 20)
        self.settings_layout.setSpacing(15)

        # 模式选择
        self.mode_label = BodyLabel("转换模式:", self)
        self.merge_radio = RadioButton("合并为一个 PDF", self)
        self.single_radio = RadioButton("每张图生成一个 PDF", self)
        self.merge_radio.setChecked(True)
        bind_label(self.mode_label, self.merge_radio, name="合并为一个 PDF", description="将列表中的所有图片合并为单个 PDF 文档")
        apply_accessible_metadata(self.single_radio, "每张图生成一个 PDF", "将每张图片分别导出为独立的 PDF 文档")
        
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.merge_radio)
        self.mode_group.addButton(self.single_radio)

        self.settings_layout.addWidget(self.mode_label, 0, 0)
        self.settings_layout.addWidget(self.merge_radio, 0, 1)
        self.settings_layout.addWidget(self.single_radio, 0, 2)
        
        self.vbox.addWidget(self.settings_card)

        # 文件列表
        self.content_layout = QHBoxLayout()
        self.list_widget = DragDropListWidget(self, enable_reorder=True)
        apply_accessible_metadata(self.list_widget, "待转换图片列表", self.list_widget.placeholder_text)
        self.list_widget.files_dropped.connect(self.on_files_dropped)
        self.list_widget.list_changed.connect(self._update_controls_state)

        self.reorder_toolbar = self.list_widget.reorder_toolbar
        self.up_btn = self.reorder_toolbar.up_btn
        self.down_btn = self.reorder_toolbar.down_btn
        self.remove_btn = self.reorder_toolbar.remove_btn

        self.list_panel_layout = QVBoxLayout()
        self.list_panel_layout.setContentsMargins(0, 0, 0, 0)
        self.list_panel_layout.setSpacing(8)

        self.list_header_layout = QHBoxLayout()
        self.list_header_label = BodyLabel("待转换图片", self)
        self.list_header_layout.addWidget(self.list_header_label)
        self.list_header_layout.addStretch(1)
        self.list_header_layout.addWidget(self.reorder_toolbar)
        self.list_panel_layout.addLayout(self.list_header_layout)
        self.list_panel_layout.addWidget(self.list_widget, 1)
        
        self.log_text = TextEdit(self)
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Consolas", 10))
        apply_accessible_metadata(self.log_text, "转换日志", "显示图片转 PDF 的处理日志")
        
        self.content_layout.addLayout(self.list_panel_layout, 6)
        self.content_layout.addWidget(self.log_text, 4)
        self.vbox.addLayout(self.content_layout)

        # 底部按钮
        self.bottom_layout = QHBoxLayout()
        self.add_btn = PushButton(FIF.ADD, "添加图片", self)
        self.add_btn.clicked.connect(self.add_files)
        self.clear_btn = PushButton(FIF.DELETE, "清空", self)
        self.clear_btn.clicked.connect(self.clear_files)
        
        self.start_btn = PrimaryPushButton(FIF.PLAY, "开始转换", self)
        self.start_btn.clicked.connect(self.start_conversion)
        self.start_btn.setEnabled(False)

        self.bottom_layout.addWidget(self.add_btn)
        self.bottom_layout.addWidget(self.clear_btn)
        self.bottom_layout.addStretch(1)
        self.bottom_layout.addWidget(self.start_btn)
        self.vbox.addLayout(self.bottom_layout)

        self.thread = None
        
        # 连接日志信号
        self._log_bridged.connect(self.log_text.append)
        self._finished_bridged.connect(self.on_finished)

    def _update_controls_state(self):
        self.start_btn.setEnabled(not is_busy(self) and self.list_widget.count() > 0)

    def add_files(self):
        if is_busy(self): return
        paths, _ = QFileDialog.getOpenFileNames(
            self, 
            "选择图片", 
            "", 
            "Images (*.png *.jpg *.jpeg *.bmp *.webp *.tiff)"
        )
        if paths: self.on_files_dropped(paths)

    def on_files_dropped(self, paths):
        if is_busy(self): return
        self.list_widget.add_files(paths)
        self._update_controls_state()

    def clear_files(self):
        if is_busy(self): return
        self.list_widget.clear()
        self.log_text.clear()
        self._update_controls_state()

    def start_conversion(self):
        if is_busy(self): return
        files = self.list_widget.get_files()
        if not files: return
        
        merge_mode = self.merge_radio.isChecked()
        
        if merge_mode:
            # 合并模式：选择保存文件路径
            output_path, _ = QFileDialog.getSaveFileName(
                self, 
                "保存 PDF", 
                "merged.pdf", 
                "PDF Files (*.pdf)"
            )
            if not output_path: return
        else:
            # 单文件模式：选择保存目录
            output_path = QFileDialog.getExistingDirectory(self, "选择保存目录")
            if not output_path: return

        self.start_btn.setEnabled(False)
        for control in (
            self.list_widget,
            self.add_btn,
            self.clear_btn,
            self.merge_radio,
            self.single_radio,
        ):
            control.setEnabled(False)
        self.log_text.append("开始转换任务...")
        
        self.thread = WorkerThread(
            self.converter.convert, files, output_path, merge_mode,
            on_log=self._log_bridged.emit,
            on_finished=self._finished_bridged.emit,
        )
        self.thread.error.connect(lambda msg: self.on_finished(False, msg))
        self.thread.start()

    def on_finished(self, success, msg):
        self.thread = None
        for control in (
            self.list_widget,
            self.add_btn,
            self.clear_btn,
            self.merge_radio,
            self.single_radio,
        ):
            control.setEnabled(True)
        self._update_controls_state()
        if success: notify_success("完成", msg, parent=self)
        else: notify_error("错误", msg, parent=self)
