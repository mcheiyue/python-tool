from PyQt6.QtWidgets import QVBoxLayout, QApplication, QLabel
from PyQt6.QtCore import Qt
from qfluentwidgets import StrongBodyLabel, BodyLabel

from ui.accessibility import apply_accessible_metadata
from ui.design_system import Colors, bind_theme_change
from ui.widgets.notifications import notify_success
from .accessible_card import AccessibleClickableCard


class ColorCard(AccessibleClickableCard):
    def __init__(self, color_data, parent=None):
        super().__init__(parent)
        self.setFixedSize(160, 180)
        self.hex_code = color_data['hex']
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        
        # 色块
        self.color_block = QLabel()
        self.color_block.setFixedHeight(100)
        
        # Hex
        self.hex_label = StrongBodyLabel(color_data['hex'])
        self.hex_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        # 占比
        prop = color_data['proportion'] * 100
        self.prop_label = BodyLabel(f"{prop:.1f}%")
        self.prop_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.prop_label.setTextColor(Colors.TEXT_MUTED_LIGHT, Colors.TEXT_MUTED_DARK)
        
        layout.addWidget(self.color_block)
        layout.addSpacing(5)
        layout.addWidget(self.hex_label)
        layout.addWidget(self.prop_label)
        
        self.setToolTip("点击或按 Enter/Space 复制 Hex 代码")
        apply_accessible_metadata(
            self,
            f"颜色 {self.hex_code}，占比 {prop:.1f}%",
            f"按 Enter 或 Space 复制 Hex 颜色代码 {self.hex_code}",
        )
        self.clicked.connect(self.copy_hex)
        bind_theme_change(self, self.updateStyle)

    def updateStyle(self):
        bg = Colors.surface_card()
        hover_bg = Colors.surface_hover()
        border = Colors.border()
        focus = Colors.focus_ring()
        self.setStyleSheet(f"""
            ColorCard {{
                border: 1px solid {border};
                border-radius: 8px;
                background-color: {bg};
            }}
            ColorCard:hover {{
                border: 1px solid {focus};
                background-color: {hover_bg};
            }}
        """)
        self.color_block.setStyleSheet(
            f"background-color: {self.hex_code}; border: 1px solid {border}; border-radius: 6px;"
        )

    def copy_hex(self):
        QApplication.clipboard().setText(self.hex_code)
        notify_success("已复制", f"Hex 代码 {self.hex_code} 已复制到剪贴板", parent=self.window())
