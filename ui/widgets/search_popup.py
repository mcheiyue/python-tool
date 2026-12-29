from PyQt6.QtWidgets import QListWidget, QListWidgetItem, QWidget, QVBoxLayout, QLabel
from PyQt6.QtCore import Qt, pyqtSignal, QSize
from PyQt6.QtGui import QColor, QFont, QIcon
from qfluentwidgets import FluentIcon

from core.utils.fuzzy_search import SearchResult
from ui.accessibility import apply_accessible_metadata, set_list_item_accessible_text
from ui.design_system import Colors, bind_theme_change

class SearchResultItem(QWidget):
    """自定义搜索结果项组件"""
    def __init__(self, result: SearchResult, icon: QIcon | None = None, parent=None):
        super().__init__(parent)
        self.result = result
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(2)
        
        # 标题行
        self.title_label = QLabel(result.name)
        self.title_label.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
        
        # 描述行
        self.desc_label = QLabel(result.description)
        self.desc_label.setFont(QFont("Segoe UI", 9))
        self.desc_label.setWordWrap(True)
        
        layout.addWidget(self.title_label)
        layout.addWidget(self.desc_label)

        apply_accessible_metadata(self, result.name, result.description)
        bind_theme_change(self, self.updateStyle)

    def updateStyle(self):
        self.title_label.setStyleSheet(f"color: {Colors.text_primary()};")
        self.desc_label.setStyleSheet(f"color: {Colors.text_muted()};")
        self.hover_bg = Colors.surface_hover()

class SearchResultPopup(QListWidget):
    """搜索结果弹出窗口"""
    
    itemClicked = pyqtSignal(str)  # 发送功能名称
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        
        self.setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        apply_accessible_metadata(self, "搜索结果列表", "使用方向键选择功能，按回车键打开")
        
        # 样式（绑定主题变更）
        bind_theme_change(self, self.updateStyle)
        
    def updateStyle(self):
        bg_color = Colors.surface_card()
        border_color = Colors.border()
        item_hover = Colors.surface_hover()
        item_sel = Colors.selection_bg()
        item_sel_text = Colors.selection_text()
        focus_ring = Colors.focus_ring()
        text_color = Colors.text_primary()
            
        self.setStyleSheet(f"""
            QListWidget {{
                background-color: {bg_color};
                border: 1px solid {border_color};
                border-radius: 8px;
                padding: 4px;
            }}
            QListWidget::item {{
                background-color: transparent;
                border: 2px solid transparent;
                border-radius: 4px;
                padding: 4px;
                color: {text_color};
            }}
            QListWidget::item:hover {{
                background-color: {item_hover};
            }}
            QListWidget::item:selected,
            QListWidget::item:selected:active,
            QListWidget::item:selected:!active {{
                background-color: {item_sel};
                border: 2px solid {focus_ring};
                color: {item_sel_text};
            }}
        """)

    def show_results(
        self,
        results: list[SearchResult],
        icons: dict[str, QIcon] | None = None,
        parent_width: int = 240,
    ):
        """显示搜索结果"""
        self.clear()
        
        if not results:
            self.hide()
            return
            
        icon_map = icons or {}
        for res in results:
            item = QListWidgetItem(self)
            # 设置数据
            item.setData(Qt.ItemDataRole.UserRole, res.name)
            set_list_item_accessible_text(item, res.name, res.description)
            
            # 创建自定义 Widget
            icon = icon_map.get(res.name)
            widget = SearchResultItem(res, icon)
            
            item.setSizeHint(QSize(parent_width - 20, 60))
            self.addItem(item)
            self.setItemWidget(item, widget)
            
        # 调整大小
        height = min(len(results) * 60 + 20, 400)
        self.resize(parent_width, height)
        self.setCurrentRow(0)
        self.show()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            if self.currentItem():
                self.itemClicked.emit(self.currentItem().data(Qt.ItemDataRole.UserRole))
                self.hide()
        elif event.key() == Qt.Key.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(event)
            
    def mouseReleaseEvent(self, event):
        item = self.itemAt(event.pos())
        if item:
            self.itemClicked.emit(item.data(Qt.ItemDataRole.UserRole))
            self.hide()
        super().mouseReleaseEvent(event)