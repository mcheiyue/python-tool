import os
from PIL import Image
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, 
                            QFileDialog, QLabel, QScrollArea, QFrame)
from PyQt6.QtGui import QFont, QAction, QKeySequence, QPixmap, QImage
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QThreadPool
from qfluentwidgets import (SubtitleLabel, BodyLabel, CardWidget, 
                            PushButton, PrimaryPushButton, TextEdit, 
                            FluentIcon as FIF, ImageLabel)
from ui.widgets.notifications import notify_success, notify_warning

from core.features.image.gemini_watermark_remover import GeminiWatermarkRemover
from ui.threads import PoolTask
from core import task_registry
from ui.accessibility import apply_accessible_metadata, bind_label
from ui.widgets import DragDropListWidget

PREVIEW_MAX_SIZE = 300


def _pil_to_qimage(image: Image.Image) -> QImage:
    """将 PIL 缩略图转为持有独立像素缓冲区的 QImage，便于安全跨线程传递。"""
    rgba = image.convert("RGBA")
    width, height = rgba.size
    data = rgba.tobytes("raw", "RGBA")
    qim = QImage(data, width, height, width * 4, QImage.Format.Format_RGBA8888)
    return qim.copy()


class WatermarkRemoveInterface(QWidget):
    _ORIGINAL_ACCESSIBLE_NAME = "原图预览"
    _PROCESSED_ACCESSIBLE_NAME = "去水印效果预览"
    _ORIGINAL_EMPTY_DESCRIPTION = "暂无原图预览，请先添加并选择图片"
    _PROCESSED_EMPTY_DESCRIPTION = "暂无去水印效果预览，请先添加并选择图片"

    # 桥接信号：处理回调在工作线程触发，经此排队回主线程
    _log_bridged = pyqtSignal(str)
    _finished_bridged = pyqtSignal(bool, str)
    _preview_ready_bridged = pyqtSignal(int, QImage, QImage, int, int)
    _preview_error_bridged = pyqtSignal(int, str)

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("watermark_remove_interface")
        self.remover = GeminiWatermarkRemover()
        
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(30, 30, 30, 30)
        self.vbox.setSpacing(20)

        # 标题和描述
        self.title = SubtitleLabel("图片去水印", self)
        self.desc = BodyLabel("移除 AI 生成图片的水印（当前支持 Gemini）", self)
        self.desc.setTextColor("#606060", "#d0d0d0")
        self.vbox.addWidget(self.title)
        self.vbox.addWidget(self.desc)

        # 主内容区域：水平布局，左侧为预览，右侧为列表
        self.content_layout = QHBoxLayout()
        self.content_layout.setSpacing(20)
        
        # === 左侧：预览区域（带滚动） ===
        self.preview_container = QWidget()
        self.preview_layout = QVBoxLayout(self.preview_container)
        self.preview_layout.setContentsMargins(0, 0, 0, 0)
        
        # 预览标题
        self.preview_title = BodyLabel("效果预览", self)
        self.preview_layout.addWidget(self.preview_title)
        
        # 滚动区域
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        
        # 预览卡片（放在滚动区域内）
        self.preview_card = CardWidget()
        self.preview_grid = QGridLayout(self.preview_card)
        self.preview_card.setMinimumWidth(620)  # 确保两列不重叠 (300*2 + 间距)
        
        # 原图
        self.original_label = QLabel("原图")
        self.original_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.original_image = ImageLabel()
        self.original_image.setFixedSize(300, 300)
        self.original_image.setBorderRadius(8, 8, 8, 8)
        bind_label(
            self.original_label,
            self.original_image,
            name=self._ORIGINAL_ACCESSIBLE_NAME,
            description=self._ORIGINAL_EMPTY_DESCRIPTION,
        )
        
        # 处理后
        self.processed_label = QLabel("处理后")
        self.processed_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.processed_image = ImageLabel()
        self.processed_image.setFixedSize(300, 300)
        self.processed_image.setBorderRadius(8, 8, 8, 8)
        bind_label(
            self.processed_label,
            self.processed_image,
            name=self._PROCESSED_ACCESSIBLE_NAME,
            description=self._PROCESSED_EMPTY_DESCRIPTION,
        )
        
        self.preview_grid.addWidget(self.original_label, 0, 0)
        self.preview_grid.addWidget(self.processed_label, 0, 1)
        self.preview_grid.addWidget(self.original_image, 1, 0)
        self.preview_grid.addWidget(self.processed_image, 1, 1)
        
        self.scroll_area.setWidget(self.preview_card)
        self.preview_layout.addWidget(self.scroll_area)
        
        # === 右侧：文件列表和操作 ===
        self.right_container = QWidget()
        self.right_layout = QVBoxLayout(self.right_container)
        self.right_layout.setContentsMargins(0, 0, 0, 0)
        
        # 文件列表
        self.list_widget = DragDropListWidget(self, "拖拽 Gemini 生成的图片到此处")
        apply_accessible_metadata(self.list_widget, "待去水印图片列表", self.list_widget.placeholder_text)
        self.list_widget.files_dropped.connect(self.on_files_dropped)
        self.list_widget.itemClicked.connect(self.on_item_clicked)
        self.list_widget.currentItemChanged.connect(self.on_current_item_changed)
        self.list_widget.itemActivated.connect(self.on_item_activated)
        
        # 日志区域
        self.log_text = TextEdit(self)
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Consolas", 9))
        self.log_text.setMaximumHeight(150)
        apply_accessible_metadata(self.log_text, "处理日志", "显示图片去水印的处理日志")
        
        # 按钮区域
        self.btn_layout = QHBoxLayout()
        self.add_btn = PushButton(FIF.ADD, "添加图片", self)
        self.add_btn.clicked.connect(self.add_files)
        
        self.clear_btn = PushButton(FIF.DELETE, "清空", self)
        self.clear_btn.clicked.connect(self.clear_files)
        
        self.start_btn = PrimaryPushButton(FIF.PLAY, "开始处理", self)
        self.start_btn.clicked.connect(self.start_processing)
        self.start_btn.setEnabled(False)
        
        self.btn_layout.addWidget(self.add_btn)
        self.btn_layout.addWidget(self.clear_btn)
        self.btn_layout.addStretch(1)
        self.btn_layout.addWidget(self.start_btn)
        
        self.right_layout.addWidget(self.list_widget, 1) # 列表占据主要空间
        self.right_layout.addWidget(self.log_text)
        self.right_layout.addLayout(self.btn_layout)
        
        # 添加左右容器到主布局
        self.content_layout.addWidget(self.preview_container, 4) # 预览占 40%
        self.content_layout.addWidget(self.right_container, 6)   # 列表占 60%
        
        self.vbox.addLayout(self.content_layout)
        
        # 初始化状态
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.preview_pool = QThreadPool(self)
        self.preview_pool.setMaxThreadCount(1)
        self._preview_request_id = 0
        self._last_preview_path = None
        self._preview_filename = ""
        
        # 连接信号
        self._log_bridged.connect(self.log_text.append)
        self._finished_bridged.connect(self.on_one_finished)
        self._preview_ready_bridged.connect(self._on_preview_ready)
        self._preview_error_bridged.connect(self._on_preview_error)

    def add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择图片", "", "Images (*.png *.jpg *.jpeg *.webp)"
        )
        if paths:
            self.on_files_dropped(paths)

    def on_files_dropped(self, paths):
        self.list_widget.add_files(paths)
        
        if self.list_widget.count() > 0:
            self.start_btn.setEnabled(self.pool.waitForDone(0))
            # 自动选择第一个文件预览
            self.list_widget.setCurrentRow(0)
            self._preview_item(self.list_widget.item(0))

    def _preview_item(self, item):
        if item is None:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if not path or path == self._last_preview_path:
            return
        self.update_preview(path)

    def on_item_clicked(self, item):
        self._preview_item(item)

    def on_current_item_changed(self, current, previous):
        self._preview_item(current)

    def on_item_activated(self, item):
        self._preview_item(item)

    def _build_preview(self, path: str) -> tuple[QImage, QImage, int, int]:
        """单次解码原图，全分辨率去水印后再缩略至 300x300 以内并转为独立 QImage。"""
        with Image.open(path) as img:
            orig_w, orig_h = img.size
            processed_img = self.remover.process_image_data(img)

            original_thumb = img.copy()
            original_thumb.thumbnail((PREVIEW_MAX_SIZE, PREVIEW_MAX_SIZE))

            processed_thumb = processed_img.copy()
            processed_thumb.thumbnail((PREVIEW_MAX_SIZE, PREVIEW_MAX_SIZE))

            return (
                _pil_to_qimage(original_thumb),
                _pil_to_qimage(processed_thumb),
                orig_w,
                orig_h,
            )

    def _run_preview_task(self, request_id: int, path: str) -> None:
        if request_id != self._preview_request_id:
            return
        original_qim, processed_qim, orig_w, orig_h = self._build_preview(path)
        if request_id != self._preview_request_id:
            return
        self._preview_ready_bridged.emit(
            request_id, original_qim, processed_qim, orig_w, orig_h
        )

    def _on_preview_ready(
        self,
        request_id: int,
        original_qim: QImage,
        processed_qim: QImage,
        orig_w: int,
        orig_h: int,
    ) -> None:
        if request_id != self._preview_request_id:
            return

        self.original_image.setImage(QPixmap.fromImage(original_qim))
        self.processed_image.setImage(QPixmap.fromImage(processed_qim))

        if orig_w >= orig_h:
            self.original_image.scaledToWidth(PREVIEW_MAX_SIZE)
            self.processed_image.scaledToWidth(PREVIEW_MAX_SIZE)
        else:
            self.original_image.scaledToHeight(PREVIEW_MAX_SIZE)
            self.processed_image.scaledToHeight(PREVIEW_MAX_SIZE)

        filename = self._preview_filename or (
            os.path.basename(str(self._last_preview_path)) if self._last_preview_path else ""
        )
        if filename:
            original_desc = f"{self._ORIGINAL_ACCESSIBLE_NAME}：{filename}，尺寸 {orig_w}×{orig_h} 像素"
            processed_desc = f"{self._PROCESSED_ACCESSIBLE_NAME}：{filename}，尺寸 {orig_w}×{orig_h} 像素"
        else:
            original_desc = f"{self._ORIGINAL_ACCESSIBLE_NAME}，尺寸 {orig_w}×{orig_h} 像素"
            processed_desc = f"{self._PROCESSED_ACCESSIBLE_NAME}，尺寸 {orig_w}×{orig_h} 像素"

        apply_accessible_metadata(
            self.original_image,
            self._ORIGINAL_ACCESSIBLE_NAME,
            original_desc,
        )
        apply_accessible_metadata(
            self.processed_image,
            self._PROCESSED_ACCESSIBLE_NAME,
            processed_desc,
        )

    def _on_preview_error(self, request_id: int, error_msg: str) -> None:
        if request_id != self._preview_request_id:
            return
        self.log_text.append(f"预览失败: {error_msg}")
        filename = self._preview_filename or (
            os.path.basename(str(self._last_preview_path)) if self._last_preview_path else ""
        )
        suffix = f"（{filename}）" if filename else ""
        apply_accessible_metadata(
            self.original_image,
            self._ORIGINAL_ACCESSIBLE_NAME,
            f"{self._ORIGINAL_ACCESSIBLE_NAME}加载失败{suffix}，无法显示预览",
        )
        apply_accessible_metadata(
            self.processed_image,
            self._PROCESSED_ACCESSIBLE_NAME,
            f"{self._PROCESSED_ACCESSIBLE_NAME}加载失败{suffix}，无法显示预览",
        )

    def update_preview(self, path):
        self._last_preview_path = path
        self._preview_filename = os.path.basename(str(path)) if path else ""
        self._preview_request_id += 1
        request_id = self._preview_request_id
        task = PoolTask(
            self._run_preview_task,
            (request_id, path),
            {},
            on_error=lambda msg, req_id=request_id: self._preview_error_bridged.emit(req_id, msg),
        )
        task.start(self.preview_pool)

    def clear_files(self):
        self._preview_request_id += 1
        self._last_preview_path = None
        self._preview_filename = ""
        self.list_widget.clear()
        self.log_text.clear()
        self.start_btn.setEnabled(False)
        self.original_image.clear()
        self.processed_image.clear()
        apply_accessible_metadata(
            self.original_image,
            self._ORIGINAL_ACCESSIBLE_NAME,
            self._ORIGINAL_EMPTY_DESCRIPTION,
        )
        apply_accessible_metadata(
            self.processed_image,
            self._PROCESSED_ACCESSIBLE_NAME,
            self._PROCESSED_EMPTY_DESCRIPTION,
        )

    def start_processing(self):
        if task_registry.registry.closing or not self.pool.waitForDone(0):
            return
        files = self.list_widget.get_files()
        if not files:
            return
            
        self.start_btn.setEnabled(False)
        self.total_count = len(files)
        self.finished_count = 0
        self.success_count = 0
        self.log_text.append("开始处理任务...")
        
        for path in files:
            task_kwargs = {
                "on_log": self._log_bridged.emit,
                "on_finished": self._finished_bridged.emit,
            }
            task = PoolTask(
                self.remover.process_image, (path,), task_kwargs,
                on_error=lambda msg: self._finished_bridged.emit(False, msg),
            )
            task.start(self.pool)

    def on_one_finished(self, success, result):
        self.finished_count += 1
        if success:
            self.success_count += 1

        if self.finished_count >= self.total_count:
            self.start_btn.setEnabled(True)
            self.log_text.append("所有任务已完成！")

            fail = self.total_count - self.success_count
            if fail > 0: notify_warning(title="处理完成", content=f"成功 {self.success_count}, 失败 {fail}", parent=self)
            else: notify_success(title="处理完成", content=f"成功处理 {self.total_count} 个图片", parent=self)
