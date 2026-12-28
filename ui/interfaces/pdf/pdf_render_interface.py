import os
from PyQt6 import sip
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QFileDialog, QGridLayout, QCheckBox
from PyQt6.QtGui import QFont
from PyQt6.QtCore import Qt, pyqtSignal
from qfluentwidgets import (SubtitleLabel, BodyLabel, PrimaryPushButton, PushButton,
                            TextEdit, LineEdit, InfoBar, FluentIcon as FIF,
                            ComboBox, SpinBox)

from core.features.pdf.pdf_page_renderer import PDFPageRenderer
from ui.widgets import DragDropListWidget, CancellableProgressWidget
from ui.threads import WorkerThread, is_busy
from core.external_tools.manager import ExternalToolManager
from ui.accessibility import apply_accessible_metadata, bind_label
from ui.design_system import Colors

class PDFRenderInterface(QWidget):
    """PDF 页面渲染界面"""

    # 桥接信号：渲染回调在工作线程触发，经此排队回主线程
    _log_bridged = pyqtSignal(str)
    _progress_bridged = pyqtSignal(int, int, str)
    _finished_bridged = pyqtSignal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("pdf_render_interface")
        self.renderer = PDFPageRenderer()
        self._gs_available = False
        self._gs_status_generation = 0
        self._status_worker = None
        
        # 监听工具状态变化
        ExternalToolManager().signals.tool_status_changed.connect(self.on_tool_status_changed)
        
        # 检查 PyMuPDF 是否可用
        if not PDFPageRenderer.is_available():
            self._show_unavailable_ui()
            return
        
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(30, 30, 30, 30)
        self.vbox.setSpacing(20)

        # 标题和描述
        self.title = SubtitleLabel("PDF 页面渲染", self)
        self.desc = BodyLabel("将 PDF 页面渲染为高清图片（支持矢量图形）", self)
        self.desc.setTextColor("#606060", "#d0d0d0")
        self.vbox.addWidget(self.title)
        self.vbox.addWidget(self.desc)
        
        # 增强模式提示 (默认创建 Checkbox，根据状态启用/禁用)
        self.gs_check = QCheckBox("使用增强渲染模式 (Ghostscript)", self)
        self.gs_check.setToolTip("使用 Ghostscript 引擎，支持更精确的色彩还原和文字渲染")
        apply_accessible_metadata(
            self.gs_check,
            "使用增强渲染模式 (Ghostscript)",
            "使用 Ghostscript 引擎，支持更精确的色彩还原和文字渲染",
        )
        self.vbox.addWidget(self.gs_check)
        
        self.gs_hint = BodyLabel("提示: 安装或启用 Ghostscript 插件可开启增强模式", self)
        self.gs_hint.setTextColor(Colors.TEXT_MUTED_LIGHT, Colors.TEXT_MUTED_DARK)
        self.vbox.addWidget(self.gs_hint)
        
        # 初始化状态
        self.update_gs_ui()

        # 内容区域：文件列表 + 日志
        self.content_layout = QHBoxLayout()
        self.list_widget = DragDropListWidget(self)
        apply_accessible_metadata(self.list_widget, "待渲染 PDF 文件列表", self.list_widget.placeholder_text)
        self.list_widget.files_dropped.connect(self.on_files_dropped)
        
        self.log_text = TextEdit(self)
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Consolas", 10))
        apply_accessible_metadata(self.log_text, "渲染日志", "显示 PDF 页面渲染的处理日志")
        
        self.content_layout.addWidget(self.list_widget, 6)
        self.content_layout.addWidget(self.log_text, 4)
        self.vbox.addLayout(self.content_layout)

        # 设置区域
        self.settings_layout = QGridLayout()
        
        # DPI 设置
        self.dpi_label = BodyLabel("渲染质量:", self)
        self.dpi_combo = ComboBox(self)
        # 只添加显示文本，DPI 值通过字典查询获取
        for name in PDFPageRenderer.DPI_OPTIONS.keys():
            self.dpi_combo.addItem(name)
        self.dpi_combo.setCurrentIndex(2)  # 默认 300 DPI
        bind_label(self.dpi_label, self.dpi_combo, description="选择 PDF 页面渲染的 DPI 清晰度")
        
        # 输出格式
        self.format_label = BodyLabel("输出格式:", self)
        self.format_combo = ComboBox(self)
        self.format_combo.addItems(['PNG', 'JPG', 'JPEG', 'WebP'])
        self.format_combo.setCurrentIndex(0)  # 默认 PNG
        bind_label(self.format_label, self.format_combo, description="选择渲染输出的图片格式")
        
        # 页面范围
        self.range_label = BodyLabel("页面范围:", self)
        self.range_combo = ComboBox(self)
        self.range_combo.addItems(['全部页面', '指定范围'])
        self.range_combo.currentTextChanged.connect(self.on_range_changed)
        bind_label(self.range_label, self.range_combo, description="选择渲染全部页面或指定页码范围")
        
        self.start_page_spin = SpinBox(self)
        self.start_page_spin.setMinimum(1)
        self.start_page_spin.setMaximum(9999)
        self.start_page_spin.setValue(1)
        self.start_page_spin.setPrefix("从第 ")
        self.start_page_spin.setSuffix(" 页")
        self.start_page_spin.setEnabled(False)
        apply_accessible_metadata(self.start_page_spin, "起始页码", "指定渲染的起始页码")
        
        self.end_page_spin = SpinBox(self)
        self.end_page_spin.setMinimum(1)
        self.end_page_spin.setMaximum(9999)
        self.end_page_spin.setValue(10)
        self.end_page_spin.setPrefix("到第 ")
        self.end_page_spin.setSuffix(" 页")
        self.end_page_spin.setEnabled(False)
        apply_accessible_metadata(self.end_page_spin, "结束页码", "指定渲染的结束页码")
        
        # 添加到网格布局
        self.settings_layout.addWidget(self.dpi_label, 0, 0)
        self.settings_layout.addWidget(self.dpi_combo, 0, 1)
        self.settings_layout.addWidget(self.format_label, 0, 2)
        self.settings_layout.addWidget(self.format_combo, 0, 3)
        
        self.settings_layout.addWidget(self.range_label, 1, 0)
        self.settings_layout.addWidget(self.range_combo, 1, 1)
        self.settings_layout.addWidget(self.start_page_spin, 1, 2)
        self.settings_layout.addWidget(self.end_page_spin, 1, 3)
        
        self.vbox.addLayout(self.settings_layout)
        
        # 进度条
        self.progress = CancellableProgressWidget(self)
        self.progress.cancel_clicked.connect(self.on_cancel_task)
        self.progress.hide()
        self.vbox.addWidget(self.progress)

        # 底部按钮区域
        self.bottom_layout = QHBoxLayout()
        self.out_label = BodyLabel("输出目录:", self)
        self.out_edit = LineEdit(self)
        bind_label(self.out_label, self.out_edit, description="指定渲染图片的保存目录")
        self.browse_btn = PushButton(FIF.FOLDER, "浏览", self)
        self.browse_btn.clicked.connect(self.browse_output)
        
        self.add_btn = PushButton(FIF.ADD, "添加 PDF", self)
        self.add_btn.clicked.connect(self.add_files)
        self.clear_btn = PushButton(FIF.DELETE, "清空", self)
        self.clear_btn.clicked.connect(self.clear_files)
        
        self.start_btn = PrimaryPushButton(FIF.PLAY, "开始渲染", self)
        self.start_btn.clicked.connect(self.start_render)
        self.start_btn.setEnabled(False)

        self.bottom_layout.addWidget(self.out_label)
        self.bottom_layout.addWidget(self.out_edit)
        self.bottom_layout.addWidget(self.browse_btn)
        self.bottom_layout.addSpacing(20)
        self.bottom_layout.addWidget(self.add_btn)
        self.bottom_layout.addWidget(self.clear_btn)
        self.bottom_layout.addWidget(self.start_btn)
        
        self.vbox.addLayout(self.bottom_layout)

        # 初始化状态
        self.thread = None
        self._log_bridged.connect(self.log_text.append)
        self._finished_bridged.connect(self.on_finished)
        self._progress_bridged.connect(self.update_progress)

    def _show_unavailable_ui(self):
        """显示不可用提示"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 30, 30, 30)
        
        title = SubtitleLabel("PDF 页面渲染", self)
        desc = BodyLabel("⚠️ PyMuPDF 模块未安装，此功能不可用", self)
        desc.setTextColor(Colors.ERROR_LIGHT, Colors.ERROR_DARK)
        
        hint = BodyLabel("请运行以下命令安装：\npip install PyMuPDF>=1.23.0", self)
        hint.setFont(QFont("Consolas", 10))
        
        layout.addWidget(title)
        layout.addWidget(desc)
        layout.addWidget(hint)
        layout.addStretch(1)

    def on_range_changed(self, text):
        """页面范围选择改变"""
        is_custom = (text == '指定范围')
        self.start_page_spin.setEnabled(is_custom)
        self.end_page_spin.setEnabled(is_custom)

    def add_files(self):
        """添加PDF文件"""
        paths, _ = QFileDialog.getOpenFileNames(self, "选择 PDF", "", "PDF (*.pdf)")
        if paths:
            self.on_files_dropped(paths)

    def on_files_dropped(self, paths):
        """处理拖放的文件"""
        self.list_widget.add_files(paths, extensions=('.pdf',))
        
        # 自动设置输出目录
        if self.list_widget.count() > 0 and not self.out_edit.text():
            first_path = self.list_widget.item(0).data(Qt.ItemDataRole.UserRole)
            if first_path:
                self.out_edit.setText(os.path.dirname(first_path))
        self.check_state()

    def browse_output(self):
        """浏览输出目录"""
        path = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if path:
            self.out_edit.setText(path)
            self.check_state()

    def clear_files(self):
        """清空文件列表"""
        self.list_widget.clear()
        self.log_text.clear()
        self.check_state()

    def check_state(self):
        """检查按钮状态"""
        self.start_btn.setEnabled(not is_busy(self) and self.list_widget.count() > 0 and bool(self.out_edit.text()))
    
    def on_cancel_task(self):
        """处理取消任务请求"""
        if self.thread and self.thread.isRunning():
            self.log_text.append("用户请求取消任务...")
            self.thread.cancel()

    def start_render(self):
        """开始渲染"""
        out_dir = self.out_edit.text()
        files = self.list_widget.get_files()
        if not files or not out_dir:
            return
        
        # 获取设置
        dpi_name = self.dpi_combo.currentText()
        dpi = PDFPageRenderer.DPI_OPTIONS[dpi_name]
        output_format = self.format_combo.currentText().lower()
        
        # 页面范围
        page_range = None
        if self.range_combo.currentText() == '指定范围':
            start = self.start_page_spin.value() - 1  # 转为 0-based
            end = self.end_page_spin.value()
            page_range = (start, end)
        
        self.start_btn.setEnabled(False)
        self.log_text.clear()
        self.progress.start(len(files))
        self.progress.show()
        
        # 创建并启动线程
        use_gs = self.gs_check.isChecked() if self.gs_check else False

        self.thread = WorkerThread(
            self.renderer.render_all, files, out_dir, dpi, output_format, page_range,
            use_ghostscript=use_gs,
            on_log=self._log_bridged.emit,
            on_progress=self._progress_bridged.emit,
            on_finished=self._finished_bridged.emit,
        )
        self.thread.error.connect(lambda msg: self.on_finished(0, 1))
        self.thread.start()

    def update_progress(self, curr, total, msg):
        """更新进度"""
        self.progress.update_progress(curr, total, msg)
        self.start_btn.setText(f"渲染中... {curr}/{total}")

    def on_finished(self, success, fail):
        """渲染完成"""
        self.start_btn.setEnabled(True)
        self.start_btn.setText("开始渲染")
        
        # 检查是否被取消
        if self.progress.is_cancelled:
            self.progress.set_complete(success=False)
            InfoBar.warning("已取消", "渲染任务已取消", duration=3000, parent=self)
        else:
            self.progress.set_complete(success=fail == 0)
            if fail > 0: InfoBar.warning("完成", f"成功 {success}, 失败 {fail}", duration=3000, parent=self)
            else: InfoBar.success("完成", f"成功渲染 {success} 个文件", duration=3000, parent=self)

    def closeEvent(self, event):
        """关闭时使尚未返回的异步状态回调失效"""
        self._gs_status_generation += 1
        super().closeEvent(event)

    def on_tool_status_changed(self, name):
        """工具状态变更"""
        if name == "ghostscript":
            self.update_gs_ui()

    def _apply_gs_status(self, is_available: bool):
        """应用已解析的 Ghostscript 可用状态"""
        self._gs_available = is_available
        self.gs_check.setEnabled(is_available)
        if not is_available:
            self.gs_check.setChecked(False)
            self.gs_check.setText("使用增强渲染模式 (Ghostscript) - 未启用")
            self.gs_hint.show()
        else:
            self.gs_check.setText("使用增强渲染模式 (Ghostscript)")
            self.gs_hint.hide()

    def update_gs_ui(self):
        """异步更新 Ghostscript 相关 UI，避免阻塞主线程"""
        if not hasattr(self, "gs_check"):
            return

        self._gs_status_generation += 1
        generation = self._gs_status_generation
        self._gs_available = False
        self.gs_check.setEnabled(False)
        self.gs_check.setChecked(False)
        self.gs_check.setText("使用增强渲染模式 (Ghostscript) - 检测中...")
        self.gs_hint.show()

        gs_tool = getattr(self.renderer, "gs_tool", None)
        if gs_tool is None:
            self._apply_gs_status(False)
            return

        def _apply(status, request=generation):
            if request != self._gs_status_generation or sip.isdeleted(self):
                return
            is_available = bool(
                status and status.get("installed") and not status.get("disabled")
            )
            self._apply_gs_status(is_available)

        self._status_worker = gs_tool.refresh_status_async(_apply)