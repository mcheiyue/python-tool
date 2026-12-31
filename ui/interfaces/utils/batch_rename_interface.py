"""批量文件重命名界面"""

import os
import threading
from PyQt6 import sip
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFileDialog, 
                             QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView)
from PyQt6.QtGui import QFont, QColor
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from qfluentwidgets import (SubtitleLabel, BodyLabel, CardWidget, PrimaryPushButton,
                            PushButton, TextEdit, LineEdit,
                            FluentIcon as FIF)
from ui.widgets.notifications import (
    notify_error,
    notify_info,
    notify_success,
    notify_warning,
    set_status_text,
)

from core.features.utils import BatchRenamer
from core.features.utils.batch_rename import filter_existing_files, scan_folder_files
from ui.threads import WorkerThread
from ui.widgets.enhanced_progress import EnhancedProgressBar
from ui.accessibility import apply_accessible_metadata, bind_label
from ui.design_system import Margins, Spacing


class _CancellableTask:
    """为单个 WorkerThread 任务提供独立的协作式取消钩子（兼容 WorkerThread.cancel -> stop()）。"""

    def __init__(self, func, *args, **kwargs):
        self.cancel_event = threading.Event()
        self._func = func
        self._args = args
        self._kwargs = kwargs

    def stop(self):
        self.cancel_event.set()

    def run(self):
        return self._func(*self._args, cancel_event=self.cancel_event, **self._kwargs)


class BatchRenameInterface(QWidget):
    """批量文件重命名界面"""

    # 桥接信号：WorkerThread 的进度回调在工作线程触发，经此排队回主线程
    _progress_bridged = pyqtSignal(int, int, str)

    # 预设模板
    PRESET_TEMPLATES = [
        ("{name}_{index}", "原名_序号"),
        ("{date}_{name}", "日期_原名"),
        ("{index}_{name}", "序号_原名"),
        ("文件_{index3}", "文件_三位序号"),
        ("{name}_{datetime}", "原名_日期时间"),
    ]
    
    MAX_FILES = 10000      # 最大文件数
    MAX_DEPTH = 10         # 最大递归深度
    _TEMPLATE_DEBOUNCE_MS = 150
    _CONFLICT_COLOR = QColor("#C42B1C")
    _READY_COLOR = QColor("#107C10")

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("batch_rename_interface")

        # 预览脏状态与防抖定时器（需在信号连接前初始化）
        self._preview_valid = False
        self._template_change_timer = QTimer(self)
        self._template_change_timer.setSingleShot(True)
        self._template_change_timer.setInterval(self._TEMPLATE_DEBOUNCE_MS)
        self._template_change_timer.timeout.connect(self.on_template_changed)
        
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(*Margins.PAGE)
        self.vbox.setSpacing(Spacing.LG)
        
        # 标题
        self.title = SubtitleLabel("批量文件重命名", self)
        self.desc = BodyLabel("支持模板变量的批量重命名工具 ({name}, {index}, {date}, {time} 等)", self)
        self.desc.setTextColor("#606060", "#d0d0d0")
        self.vbox.addWidget(self.title)
        self.vbox.addWidget(self.desc)
        
        # 模板设置卡片
        self.template_card = CardWidget(self)
        self.template_layout = QVBoxLayout(self.template_card)
        self.template_layout.setContentsMargins(*Margins.CARD)
        
        # 模板输入行
        self.template_input_layout = QHBoxLayout()
        self.template_label = BodyLabel("重命名模板:", self)
        self.template_edit = LineEdit(self)
        self.template_edit.setPlaceholderText("例如: {name}_{index} 或 文件_{date}_{index3}")
        self.template_edit.setText("{name}_{index}")
        bind_label(self.template_label, self.template_edit, description="输入批量重命名模板，支持 {name}、{index}、{date} 等变量")
        self.template_edit.textChanged.connect(self._schedule_template_changed)
        
        self.template_input_layout.addWidget(self.template_label)
        self.template_input_layout.addWidget(self.template_edit, 1)
        
        # 预设模板按钮行
        self.preset_layout = QHBoxLayout()
        self.preset_label = BodyLabel("快速模板:", self)
        self.preset_layout.addWidget(self.preset_label)
        
        for template, name in self.PRESET_TEMPLATES:
            btn = PushButton(name, self)
            btn.setFixedWidth(100)
            btn.clicked.connect(lambda checked, t=template: self.template_edit.setText(t))
            self.preset_layout.addWidget(btn)
        
        self.preset_layout.addStretch(1)
        
        # 起始序号
        self.index_layout = QHBoxLayout()
        self.index_label = BodyLabel("起始序号:", self)
        self.index_edit = LineEdit(self)
        self.index_edit.setText("1")
        self.index_edit.setFixedWidth(80)
        bind_label(self.index_label, self.index_edit, description="设置重命名序号的起始数字")
        self.index_edit.textChanged.connect(self._schedule_template_changed)
        self.index_layout.addWidget(self.index_label)
        self.index_layout.addWidget(self.index_edit)
        self.index_layout.addStretch(1)
        
        self.template_layout.addLayout(self.template_input_layout)
        self.template_layout.addSpacing(Spacing.MD)
        self.template_layout.addLayout(self.preset_layout)
        self.template_layout.addSpacing(Spacing.MD)
        self.template_layout.addLayout(self.index_layout)
        
        self.vbox.addWidget(self.template_card)
        
        # 工具栏
        self.toolbar = QHBoxLayout()
        self.add_btn = PrimaryPushButton(FIF.ADD, "添加文件", self)
        self.add_btn.clicked.connect(self.add_files)
        
        self.add_folder_btn = PushButton(FIF.FOLDER_ADD, "添加文件夹", self)
        self.add_folder_btn.clicked.connect(self.add_folder)
        
        self.clear_btn = PushButton(FIF.DELETE, "清空", self)
        self.clear_btn.clicked.connect(self.clear_files)
        
        self.preview_btn = PrimaryPushButton(FIF.VIEW, "预览", self)
        self.preview_btn.clicked.connect(self.preview_rename)
        self.preview_btn.setEnabled(False)
        
        self.toolbar.addWidget(self.add_btn)
        self.toolbar.addWidget(self.add_folder_btn)
        self.toolbar.addWidget(self.clear_btn)
        self.toolbar.addStretch(1)
        self.toolbar.addWidget(self.preview_btn)
        
        self.vbox.addLayout(self.toolbar)
        
        # 预览表格
        self.table = QTableWidget(self)
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["原文件名", "新文件名", "状态"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setTabKeyNavigation(False)
        self.table.setAlternatingRowColors(True)
        apply_accessible_metadata(self.table, "重命名预览表格", "展示原文件名、新文件名及冲突状态")
        
        self.vbox.addWidget(self.table)
        
        # 底部
        self.bottom_layout = QHBoxLayout()
        
        self.progress = EnhancedProgressBar(self)
        self.progress.hide()
        
        self.execute_btn = PrimaryPushButton(FIF.ACCEPT, "执行重命名", self)
        self.execute_btn.clicked.connect(self.execute_rename)
        self.execute_btn.setEnabled(False)
        
        self.bottom_layout.addWidget(self.progress)
        self.bottom_layout.addSpacing(Spacing.LG)
        self.bottom_layout.addWidget(self.execute_btn)
        
        self.vbox.addLayout(self.bottom_layout)
        
        # 初始化
        self.files = []
        self._file_set = set()
        self.rename_plan = []
        self.renamer = BatchRenamer()
        self.thread = None
        self._scan_thread = None
        self._preview_thread = None
        self._scan_generation = 0
        self._preview_generation = 0
        self._is_scanning = False
        self._is_previewing = False
        self._is_executing = False

        self._progress_bridged.connect(self.update_progress)

    def _show_busy_progress(self, status_text: str):
        """展示不确定进度的忙碌状态，并通过无障碍接口更新状态文本"""
        self.progress.start(0)
        self.progress.time_label.setText("")
        set_status_text(self.progress.status_label, status_text, target=self.progress)

    def _hide_busy_progress(self):
        """在非执行态下收起忙碌进度条"""
        if not self._is_executing:
            self.progress.stop(announce=False)
            self.progress.hide()

    def _sync_action_buttons(self):
        """根据当前后台任务状态统一同步操作按钮的启用状态与文案"""
        if self._is_executing:
            self.add_btn.setEnabled(False)
            self.add_folder_btn.setEnabled(False)
            self.clear_btn.setEnabled(False)
            self.preview_btn.setEnabled(False)
            self.execute_btn.setEnabled(False)
            return

        if self._is_scanning:
            self.add_btn.setEnabled(False)
            self.add_folder_btn.setEnabled(False)
            self.clear_btn.setEnabled(True)
            self.preview_btn.setEnabled(False)
            self.execute_btn.setEnabled(False)
            return

        if self._is_previewing:
            self.add_btn.setEnabled(False)
            self.add_folder_btn.setEnabled(False)
            self.clear_btn.setEnabled(True)
            self.preview_btn.setEnabled(False)
            self.execute_btn.setEnabled(False)
            return

        self.add_btn.setText("添加文件")
        self.add_folder_btn.setText("添加文件夹")
        self.preview_btn.setText("预览")
        self.execute_btn.setText("执行重命名")
        self.add_btn.setEnabled(True)
        self.add_folder_btn.setEnabled(True)
        self.clear_btn.setEnabled(True)
        self.preview_btn.setEnabled(len(self.files) > 0)
        self.execute_btn.setEnabled(self._preview_valid and len(self.rename_plan) > 0)

    def _cancel_scan_worker(self, *, restore_ui: bool = True):
        """递增扫描代际令牌并协作式取消在途的扫描/校验线程"""
        self._scan_generation += 1
        worker = self._scan_thread
        self._scan_thread = None
        was_scanning = self._is_scanning
        self._is_scanning = False
        if worker is not None:
            worker.cancel()
        if restore_ui and was_scanning:
            self._hide_busy_progress()
            self._sync_action_buttons()

    def _cancel_preview_worker(self, *, restore_ui: bool = True):
        """递增预览代际令牌并协作式取消在途的预览线程"""
        self._preview_generation += 1
        worker = self._preview_thread
        self._preview_thread = None
        was_previewing = self._is_previewing
        self._is_previewing = False
        if worker is not None:
            worker.cancel()
        if restore_ui and was_previewing:
            self._hide_busy_progress()
            self._sync_action_buttons()

    def closeEvent(self, event):
        """页面关闭时协作式取消所有后台扫描与预览线程"""
        self._template_change_timer.stop()
        self._cancel_scan_worker(restore_ui=False)
        self._cancel_preview_worker(restore_ui=False)
        super().closeEvent(event)
    
    def add_files(self):
        """添加文件"""
        if self._is_executing:
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "选择文件", "", "所有文件 (*.*)")
        if paths:
            self._start_files_validation(paths)

    def _start_files_validation(self, paths):
        """在后台线程中校验直接选择的文件路径，避免主线程 I/O 阻塞"""
        if self._is_executing:
            return

        self._cancel_scan_worker(restore_ui=False)
        self._cancel_preview_worker(restore_ui=False)
        self._template_change_timer.stop()
        self._preview_valid = False
        self.rename_plan = []

        token = self._scan_generation
        self._is_scanning = True
        self.add_btn.setText("校验中...")
        self._show_busy_progress("正在校验所选文件...")
        self._sync_action_buttons()

        task = _CancellableTask(filter_existing_files, tuple(paths))
        worker = WorkerThread(task.run)
        self._scan_thread = worker
        worker.finished.connect(lambda result, t=token, w=worker: self._on_files_validated(t, w, result))
        worker.error.connect(lambda msg, t=token, w=worker: self._on_scan_error(t, w, msg))
        worker.cancelled.connect(lambda t=token, w=worker: self._on_scan_cancelled(t, w))
        worker.start()

    def _on_files_validated(self, token: int, worker: WorkerThread, valid_paths):
        """后台文件校验完成回调"""
        if sip.isdeleted(self) or token != self._scan_generation:
            return
        if self._scan_thread is worker:
            self._scan_thread = None
        self._is_scanning = False
        self._hide_busy_progress()
        if valid_paths:
            self.on_files_added(valid_paths, verified_files=True)
        self._sync_action_buttons()
    
    def add_folder(self):
        """添加文件夹中的所有文件"""
        if self._is_executing:
            return
        folder = QFileDialog.getExistingDirectory(self, "选择文件夹")
        if not folder:
            return
        self._start_folder_scan(folder)

    def _start_folder_scan(self, folder: str):
        """在后台线程中递归扫描文件夹，避免阻塞 Qt 主线程"""
        if self._is_executing:
            return

        self._cancel_scan_worker(restore_ui=False)
        self._cancel_preview_worker(restore_ui=False)
        self._template_change_timer.stop()
        self._preview_valid = False
        self.rename_plan = []

        token = self._scan_generation
        self._is_scanning = True
        self.add_folder_btn.setText("扫描中...")
        self._show_busy_progress("正在扫描文件夹...")
        self._sync_action_buttons()

        task = _CancellableTask(
            scan_folder_files,
            folder,
            max_files=self.MAX_FILES,
            max_depth=self.MAX_DEPTH,
        )
        worker = WorkerThread(task.run)
        self._scan_thread = worker
        worker.finished.connect(lambda result, t=token, w=worker: self._on_folder_scan_finished(t, w, result))
        worker.error.connect(lambda msg, t=token, w=worker: self._on_scan_error(t, w, msg))
        worker.cancelled.connect(lambda t=token, w=worker: self._on_scan_cancelled(t, w))
        worker.start()

    def _on_folder_scan_finished(self, token: int, worker: WorkerThread, result):
        """后台文件夹扫描完成回调"""
        if sip.isdeleted(self) or token != self._scan_generation:
            return
        if self._scan_thread is worker:
            self._scan_thread = None
        self._is_scanning = False
        self._hide_busy_progress()

        files, max_exceeded, depth_exceeded = result
        if files:
            self.on_files_added(files, verified_files=True)

            # 显示警告信息
            if max_exceeded:
                notify_warning(
                    "文件数量限制",
                    f"已达到最大文件数限制 ({self.MAX_FILES})，部分文件未添加",
                    parent=self
                )
            elif depth_exceeded:
                notify_info(
                    "深度限制",
                    f"已达到最大递归深度 ({self.MAX_DEPTH} 层)，更深层级的文件未添加",
                    parent=self
                )
        else:
            notify_warning("提示", "该文件夹中没有文件", parent=self)

        self._sync_action_buttons()

    def _on_scan_error(self, token: int, worker: WorkerThread, message: str):
        """后台文件夹扫描或文件校验出错回调"""
        if sip.isdeleted(self) or token != self._scan_generation:
            return
        if self._scan_thread is worker:
            self._scan_thread = None
        self._is_scanning = False
        self._hide_busy_progress()
        self._sync_action_buttons()
        notify_error("扫描失败", f"扫描文件出错: {message}", parent=self)

    def _on_scan_cancelled(self, token: int, worker: WorkerThread):
        """后台文件夹扫描或文件校验被取消回调"""
        if sip.isdeleted(self) or token != self._scan_generation:
            return
        if self._scan_thread is worker:
            self._scan_thread = None
        self._is_scanning = False
        self._hide_busy_progress()
        self._sync_action_buttons()
    
    def on_files_added(self, paths, *, verified_files: bool = False):
        """处理添加的文件"""
        count = 0
        if verified_files:
            for p in paths:
                if p not in self._file_set:
                    self._file_set.add(p)
                    self.files.append(p)
                    count += 1
        else:
            for p in paths:
                if p not in self._file_set and os.path.isfile(p):
                    self._file_set.add(p)
                    self.files.append(p)
                    count += 1
        
        if count > 0:
            self._cancel_preview_worker(restore_ui=False)
            self._template_change_timer.stop()
            self._preview_valid = False
            self.rename_plan = []
            self.execute_btn.setEnabled(False)
            notify_success("成功", f"已添加 {count} 个文件", parent=self)
            self.update_file_list()
            self._sync_action_buttons()
    
    def clear_files(self):
        """清空文件列表"""
        self._cancel_scan_worker(restore_ui=False)
        self._cancel_preview_worker(restore_ui=False)
        self._template_change_timer.stop()
        self._preview_valid = False
        self.files = []
        self._file_set.clear()
        self.rename_plan = []
        self.table.setRowCount(0)
        self._hide_busy_progress()
        self._sync_action_buttons()

    def _set_table_item(self, row: int, col: int, text: str, color: QColor | None = None):
        """复用或创建单元格项，避免批量更新时重复分配 QTableWidgetItem"""
        item = self.table.item(row, col)
        if item is None:
            item = QTableWidgetItem(text)
            self.table.setItem(row, col, item)
        else:
            item.setText(text)
        if color is not None:
            item.setForeground(color)
        else:
            item.setData(Qt.ItemDataRole.ForegroundRole, None)
        return item

    def _schedule_template_changed(self, *_args):
        """模板或起始序号变更时防抖触发预览失效，并立即取消在途预览"""
        if self._is_previewing:
            self._cancel_preview_worker(restore_ui=True)
        if not self._preview_valid or not self.files:
            return
        self.execute_btn.setEnabled(False)
        self._template_change_timer.start()
    
    def update_file_list(self):
        """更新文件列表显示"""
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(self.files))
            for i, path in enumerate(self.files):
                self._set_table_item(i, 0, os.path.basename(path))
                self._set_table_item(i, 1, "")
                self._set_table_item(i, 2, "待预览")
        finally:
            self.table.setUpdatesEnabled(True)
    
    def on_template_changed(self):
        """模板改变时，清空预览（每次有效预览后最多重置一次）"""
        self._template_change_timer.stop()
        if self._is_previewing:
            self._cancel_preview_worker(restore_ui=True)
        if not self._preview_valid:
            return
        self._preview_valid = False
        self.rename_plan = []
        self.execute_btn.setEnabled(False)
        if len(self.files) > 0:
            self.table.setUpdatesEnabled(False)
            try:
                for i in range(self.table.rowCount()):
                    self._set_table_item(i, 1, "")
                    self._set_table_item(i, 2, "模板已更改，请重新预览")
            finally:
                self.table.setUpdatesEnabled(True)

    def _render_preview_plan(self, rename_plan) -> int:
        """批量渲染重命名预览表格并返回冲突数量（保持单元格复用逻辑不变）"""
        conflict_count = 0
        self.table.setUpdatesEnabled(False)
        try:
            if self.table.rowCount() != len(rename_plan):
                self.table.setRowCount(len(rename_plan))
            for i, plan in enumerate(rename_plan):
                # 原文件名
                self._set_table_item(i, 0, plan['original_name'])

                # 新文件名
                if plan['conflict']:
                    self._set_table_item(i, 1, plan['new_name'], self._CONFLICT_COLOR)
                    self._set_table_item(i, 2, f"⚠️ {plan['conflict_msg']}", self._CONFLICT_COLOR)
                    conflict_count += 1
                else:
                    self._set_table_item(i, 1, plan['new_name'])
                    self._set_table_item(i, 2, "✅ 就绪", self._READY_COLOR)
        finally:
            self.table.setUpdatesEnabled(True)
        return conflict_count
    
    def preview_rename(self):
        """预览重命名结果（主线程同步校验参数，后台 WorkerThread 生成预览计划）"""
        if self._is_scanning or self._is_executing:
            return
        if not self.files:
            notify_warning("提示", "请先添加文件", parent=self)
            return
        
        template = self.template_edit.text()
        
        # 验证模板
        valid, msg = self.renamer.validate_template(template)
        if not valid:
            notify_error("模板错误", msg, parent=self)
            return
        
        # 获取起始序号
        try:
            start_index = int(self.index_edit.text())
        except ValueError:
            notify_error("错误", "起始序号必须是数字", parent=self)
            return
        
        # 取消尚未触发的防抖重置与旧的在途预览，并在后台生成新预览
        self._template_change_timer.stop()
        self._cancel_preview_worker(restore_ui=False)
        self._preview_valid = False
        self.rename_plan = []

        token = self._preview_generation
        files_snapshot = tuple(self.files)
        self._is_previewing = True
        self.preview_btn.setText("预览中...")
        self._show_busy_progress("正在生成重命名预览...")
        self._sync_action_buttons()

        task = _CancellableTask(
            self.renamer.preview,
            files_snapshot,
            template,
            start_index,
        )
        worker = WorkerThread(task.run)
        self._preview_thread = worker
        worker.finished.connect(lambda result, t=token, w=worker: self._on_preview_finished(t, w, result))
        worker.error.connect(lambda err, t=token, w=worker: self._on_preview_error(t, w, err))
        worker.cancelled.connect(lambda t=token, w=worker: self._on_preview_cancelled(t, w))
        worker.start()

    def _on_preview_finished(self, token: int, worker: WorkerThread, result):
        """后台预览生成完成回调"""
        if sip.isdeleted(self) or token != self._preview_generation:
            return
        if self._preview_thread is worker:
            self._preview_thread = None
        self._is_previewing = False
        self._hide_busy_progress()

        self.rename_plan = result or []
        conflict_count = self._render_preview_plan(self.rename_plan)
        
        # 显示结果
        if conflict_count > 0:
            notify_warning(
                "警告", 
                f"预览完成，发现 {conflict_count} 个冲突，这些文件将被跳过",
                parent=self
            )
        else:
            notify_success("成功", "预览完成，无冲突", parent=self)
        
        self._preview_valid = True
        self._sync_action_buttons()

    def _on_preview_error(self, token: int, worker: WorkerThread, message: str):
        """后台预览生成出错回调"""
        if sip.isdeleted(self) or token != self._preview_generation:
            return
        if self._preview_thread is worker:
            self._preview_thread = None
        self._is_previewing = False
        self._preview_valid = False
        self.rename_plan = []
        self._hide_busy_progress()
        self._sync_action_buttons()
        notify_error("预览失败", f"生成预览出错: {message}", parent=self)

    def _on_preview_cancelled(self, token: int, worker: WorkerThread):
        """后台预览被取消回调"""
        if sip.isdeleted(self) or token != self._preview_generation:
            return
        if self._preview_thread is worker:
            self._preview_thread = None
        self._is_previewing = False
        self._hide_busy_progress()
        self._sync_action_buttons()
    
    def execute_rename(self):
        """执行重命名"""
        if self._is_scanning or self._is_previewing or self._is_executing:
            return
        if not self.rename_plan:
            notify_warning("提示", "请先预览重命名结果", parent=self)
            return
        
        # 禁用按钮
        self._is_executing = True
        self._sync_action_buttons()
        
        # 创建并启动线程（进度回调经桥接信号回主线程）
        self.thread = WorkerThread(
            self.renamer.execute,
            self.rename_plan,
            on_progress=self._progress_bridged.emit,
        )
        self.thread.finished.connect(self.on_rename_finished)
        self.thread.error.connect(self.on_rename_error)
        self.thread.start()
    
    def update_progress(self, curr, total, msg):
        """更新进度"""
        self.progress.update_progress(curr, total, msg)
        self.execute_btn.setText(f"重命名中... ({curr}/{total})")

    def _restore_ui(self):
        """恢复按钮状态并收起进度条"""
        self._is_executing = False
        self.progress.stop()
        self.progress.hide()
        self._sync_action_buttons()

    def on_rename_finished(self, result=None):
        """重命名完成"""
        self._restore_ui()
        # execute 把冲突跳过与重命名异常都记入返回值且从不抛异常，故部分失败也走本回调
        success, fail = result or (0, 0)
        if fail > 0: notify_warning("完成", f"成功 {success}, 失败 {fail}", parent=self)
        else: notify_success("完成", "批量重命名已完成", parent=self)

        # 清空列表，重新开始
        self.clear_files()

    def on_rename_error(self, message: str):
        """重命名执行失败（WorkerThread.error）"""
        self._restore_ui()
        notify_error("失败", f"重命名出错: {message}", parent=self)