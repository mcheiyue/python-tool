from PyQt6.QtWidgets import QVBoxLayout, QApplication, QLabel
from PyQt6.QtCore import Qt
from qfluentwidgets import CardWidget, StrongBodyLabel, BodyLabel, InfoBar

from ui.accessibility import apply_accessible_metadata
from ui.design_system import Colors, bind_theme_change

class ColorCard(CardWidget):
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
        
        self.setToolTip("点击复制 Hex 代码")
        apply_accessible_metadata(
            self,
            f"颜色 {self.hex_code} ({prop:.1f}%)",
            "点击复制该颜色的 Hex 代码到剪贴板",
        )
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

    def mousePressEvent(self, event):
        QApplication.clipboard().setText(self.hex_code)
        InfoBar.success("已复制", f"Hex 代码 {self.hex_code} 已复制到剪贴板", duration=1500, parent=self.window())
