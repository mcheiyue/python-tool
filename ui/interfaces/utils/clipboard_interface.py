import os
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFileDialog, QSizePolicy
from PyQt6.QtGui import QPixmap, QImage, QAction, QKeySequence
from PyQt6.QtCore import Qt, QTimer
from qfluentwidgets import (SubtitleLabel, BodyLabel, CardWidget, PushButton, PrimaryPushButton, FluentIcon as FIF, ComboBox, ImageLabel)
from ui.widgets.notifications import notify_error, notify_success, notify_warning

from core.features.image.clipboard_handler import ClipboardImageHandler
from ui.threads import WorkerThread, is_busy
from ui.widgets import DragDropListWidget
from ui.accessibility import apply_accessible_metadata, bind_label
from ui.design_system import Colors, Spacing, bind_theme_change

class ClipboardInterface(QWidget):
    _PREVIEW_ACCESSIBLE_NAME = "剪贴板图片预览"
    _PREVIEW_EMPTY_DESCRIPTION = "暂无剪贴板图片预览"

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("clipboard_interface")
        self.handler = ClipboardImageHandler()
        self.current_image = None
        self.thread = None
        self._pending_save_path = None
        self._pending_copy_path = None
        
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(30, 30, 30, 30)
        self.vbox.setSpacing(20)

        self.title = SubtitleLabel("剪贴板图片助手", self)
        self.desc = BodyLabel("快速查看、保存剪贴板中的图片，或将本地图片复制到剪贴板", self)
        self.desc.setTextColor("#606060", "#d0d0d0")
        self.vbox.addWidget(self.title)
        self.vbox.addWidget(self.desc)

        # 主内容区：左侧预览，右侧操作
        self.h_layout = QHBoxLayout()
        self.h_layout.setSpacing(20)
        
        # 左侧：预览卡片
        self.preview_card = CardWidget(self)
        self.preview_layout = QVBoxLayout(self.preview_card)
        
        self.preview_label = ImageLabel(self.preview_card)
        self.preview_label.setBorderRadius(8, 8, 8, 8)
        self.preview_label.setScaledContents(True) # 允许缩放
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.preview_label.setMinimumSize(400, 300)
        apply_accessible_metadata(
            self.preview_label,
            self._PREVIEW_ACCESSIBLE_NAME,
            self._PREVIEW_EMPTY_DESCRIPTION,
        )
        
        self.placeholder_label = QLabel("剪贴板无图片", self.preview_card)
        self.placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bind_theme_change(
            self.placeholder_label,
            lambda: self.placeholder_label.setStyleSheet(f"color: {Colors.text_muted()}; font-size: 16px;"),
        )
        
        self.preview_layout.addWidget(self.preview_label)
        self.preview_layout.addWidget(self.placeholder_label)
        
        # 右侧：操作面板
        self.control_panel = QWidget()
        self.control_layout = QVBoxLayout(self.control_panel)
        self.control_layout.setContentsMargins(0, 0, 0, 0)
        self.control_layout.setSpacing(15)
        
        # 1. 获取与保存
        self.section1_title = BodyLabel("获取与保存", self)
        self.refresh_btn = PrimaryPushButton(FIF.SYNC, "刷新剪贴板内容", self)
        self.refresh_btn.clicked.connect(self.refresh_preview)
        
        self.save_fmt_layout = QHBoxLayout()
        self.save_fmt_layout.setSpacing(Spacing.SM)
        self.save_fmt_label = BodyLabel("保存格式:", self)
        self.save_fmt_combo = ComboBox(self)
        self.save_fmt_combo.addItems(['PNG', 'JPG', 'BMP', 'WEBP'])
        self.save_fmt_combo.setCurrentText('PNG')
        bind_label(self.save_fmt_label, self.save_fmt_combo, description="选择保存剪贴板图片时的输出格式")
        self.save_fmt_layout.addWidget(self.save_fmt_label)
        self.save_fmt_layout.addWidget(self.save_fmt_combo, 1)
        
        self.save_btn = PushButton(FIF.SAVE, "保存到文件...", self)
        self.save_btn.clicked.connect(self.save_to_file)
        self.save_btn.setEnabled(False)
        
        self.control_layout.addWidget(self.section1_title)
        self.control_layout.addWidget(self.refresh_btn)
        self.control_layout.addLayout(self.save_fmt_layout)
        self.control_layout.addWidget(self.save_btn)
        
        self.control_layout.addSpacing(20)
        
        # 2. 复制到剪贴板
        self.section2_title = BodyLabel("复制到剪贴板", self)
        self.drop_area = DragDropListWidget(self, "拖拽图片文件到此处\n自动复制到剪贴板")
        apply_accessible_metadata(self.drop_area, "拖拽复制到剪贴板区域", self.drop_area.placeholder_text)
        self.drop_area.files_dropped.connect(self.copy_file_to_clipboard)
        self.drop_area.setFixedHeight(150)
        
        self.pick_btn = PushButton(FIF.FOLDER, "选择图片文件...", self)
        self.pick_btn.clicked.connect(self.pick_file_to_copy)
        
        self.control_layout.addWidget(self.section2_title)
        self.control_layout.addWidget(self.drop_area)
        self.control_layout.addWidget(self.pick_btn)
        self.control_layout.addStretch(1)

        self.h_layout.addWidget(self.preview_card, 2)
        self.h_layout.addWidget(self.control_panel, 1)
        
        self.vbox.addLayout(self.h_layout)
        
        # 初始刷新
        QTimer.singleShot(100, self.refresh_preview)

    def _has_valid_image(self) -> bool:
        return self.current_image is not None and not (
            isinstance(self.current_image, QImage) and self.current_image.isNull()
        )

    def _set_busy(self, busy: bool):
        for control in (self.refresh_btn, self.save_fmt_combo, self.drop_area, self.pick_btn):
            control.setEnabled(not busy)
        self.save_btn.setEnabled(not busy and self._has_valid_image())

    def _apply_preview_image(self, qimg: QImage):
        self.current_image = qimg
        pixmap = QPixmap.fromImage(qimg)

        # 调整显示逻辑
        self.preview_label.setImage(pixmap)
        self.preview_label.show()
        self.placeholder_label.hide()
        self.save_btn.setEnabled(not is_busy(self))

        # 更新描述
        self.title.setText(f"剪贴板图片 ({qimg.width()}x{qimg.height()})")
        apply_accessible_metadata(
            self.preview_label,
            self._PREVIEW_ACCESSIBLE_NAME,
            f"剪贴板图片预览，尺寸 {qimg.width()}×{qimg.height()} 像素",
        )

    def refresh_preview(self):
        """刷新剪贴板预览"""
        if is_busy(self):
            return
        try:
            qimg = self.handler.get_qimage()
            if qimg is not None and not qimg.isNull():
                self._apply_preview_image(qimg)
            else:
                self.current_image = None
                self.preview_label.hide()
                self.placeholder_label.show()
                self.save_btn.setEnabled(False)
                self.title.setText("剪贴板图片助手")
                apply_accessible_metadata(
                    self.preview_label,
                    self._PREVIEW_ACCESSIBLE_NAME,
                    self._PREVIEW_EMPTY_DESCRIPTION,
                )
                
                # 提示
                notify_warning(
                    title="无图片",
                    content="剪贴板中没有发现图片数据",
                    parent=self
                )
        except Exception as e:
            err_detail = str(e).strip()
            err_desc = (
                f"剪贴板图片加载失败：{err_detail}"
                if err_detail
                else "剪贴板图片加载失败，暂无可用预览"
            )
            apply_accessible_metadata(
                self.preview_label,
                self._PREVIEW_ACCESSIBLE_NAME,
                err_desc,
            )
            notify_error(title="错误", content=str(e), parent=self)

    def save_to_file(self):
        """保存当前图片"""
        if is_busy(self):
            return
        if not self._has_valid_image():
            return
            
        fmt = self.save_fmt_combo.currentText()
        path, _ = QFileDialog.getSaveFileName(self, "保存图片", f"clipboard_image.{fmt.lower()}", f"Image (*.{fmt.lower()})")
        
        if not path or is_busy(self):
            return

        if isinstance(self.current_image, QImage):
            image_snapshot = QImage(self.current_image)
        elif hasattr(self.current_image, "copy"):
            image_snapshot = self.current_image.copy()
        else:
            image_snapshot = self.current_image

        self._pending_save_path = path
        self._set_busy(True)
        thread = WorkerThread(self.handler.save_image, path, fmt, image=image_snapshot)
        self.thread = thread
        thread.finished.connect(self._on_save_finished)
        thread.error.connect(self._on_save_error)
        thread.cancelled.connect(self._on_worker_cancelled)
        thread.start()
        if thread.is_cancelled and not thread.isRunning():
            self._on_worker_cancelled()

    def _on_save_finished(self, ok):
        path = self._pending_save_path
        self._pending_save_path = None
        self.thread = None
        self._set_busy(False)
        if ok:
            notify_success(title="保存成功", content=f"图片已保存至 {path}", parent=self)
        else:
            notify_error(title="保存失败", content="无法保存图片文件", parent=self)

    def _on_save_error(self, msg):
        self._pending_save_path = None
        self.thread = None
        self._set_busy(False)
        notify_error(title="保存失败", content=msg or "无法保存图片文件", parent=self)

    def copy_file_to_clipboard(self, paths):
        """将文件复制到剪贴板"""
        if is_busy(self):
            return
        if not paths:
            return
        
        # 仅处理第一个文件
        path = paths[0]
        # 清空列表，保持区域干净
        self.drop_area.clear()

        self._pending_copy_path = path
        self._set_busy(True)
        thread = WorkerThread(self.handler.load_image_file, path)
        self.thread = thread
        thread.finished.connect(self._on_copy_finished)
        thread.error.connect(self._on_copy_error)
        thread.cancelled.connect(self._on_worker_cancelled)
        thread.start()
        if thread.is_cancelled and not thread.isRunning():
            self._on_worker_cancelled()

    def _on_copy_finished(self, qimg):
        path = self._pending_copy_path
        self._pending_copy_path = None
        self.thread = None
        if (
            qimg is not None
            and isinstance(qimg, QImage)
            and not qimg.isNull()
            and self.handler.set_qimage(qimg, image_path=path)
        ):
            self._apply_preview_image(qimg)
            self._set_busy(False)
            notify_success(
                title="复制成功",
                content=f"已将 {os.path.basename(path)} 复制到剪贴板",
                parent=self,
            )
        else:
            if not self._has_valid_image():
                apply_accessible_metadata(
                    self.preview_label,
                    self._PREVIEW_ACCESSIBLE_NAME,
                    "剪贴板图片加载失败，无法读取图片或格式不支持",
                )
            self._set_busy(False)
            notify_error(title="复制失败", content="无法读取图片或格式不支持", parent=self)

    def _on_copy_error(self, msg):
        self._pending_copy_path = None
        self.thread = None
        if not self._has_valid_image():
            err_detail = (msg or "").strip()
            err_desc = (
                f"剪贴板图片加载失败：{err_detail}"
                if err_detail
                else "剪贴板图片加载失败，无法读取图片或格式不支持"
            )
            apply_accessible_metadata(
                self.preview_label,
                self._PREVIEW_ACCESSIBLE_NAME,
                err_desc,
            )
        self._set_busy(False)
        notify_error(title="复制失败", content=msg or "无法读取图片或格式不支持", parent=self)

    def _on_worker_cancelled(self):
        self._pending_save_path = None
        self._pending_copy_path = None
        self.thread = None
        self._set_busy(False)

    def pick_file_to_copy(self):
        if is_busy(self):
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择图片", "", "Images (*.png *.jpg *.jpeg *.bmp *.webp)")
        if path:
            self.copy_file_to_clipboard([path])