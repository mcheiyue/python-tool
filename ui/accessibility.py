"""共享无障碍元数据辅助模块。

统一封装 Qt 的 accessibleName / accessibleDescription、QLabel.setBuddy
以及列表项的 AccessibleTextRole / AccessibleDescriptionRole，
以满足 WCAG 2.2 SC 1.1.1、1.3.1、3.3.2 与 4.1.2 要求。
"""

from PyQt6.QtCore import Qt


def _clean_label_text(text: str) -> str:
    """清理标签末尾的冒号与空白，生成适合屏幕阅读器朗读的名称。"""
    return (text or "").strip().rstrip(":：").strip()


def apply_accessible_metadata(widget, name: str, description: str = ""):
    """为控件设置无障碍名称与可选描述。"""
    clean_name = (name or "").strip()
    if clean_name:
        widget.setAccessibleName(clean_name)
    clean_desc = (description or "").strip()
    if clean_desc:
        widget.setAccessibleDescription(clean_desc)
    return widget


def bind_label(label, control, name: str | None = None, description: str = ""):
    """将 QLabel 与输入控件通过 setBuddy 绑定，并同步设置无障碍名称与描述。"""
    if hasattr(label, "setBuddy"):
        label.setBuddy(control)
    resolved_name = name if name is not None else _clean_label_text(label.text())
    return apply_accessible_metadata(control, resolved_name, description)


def set_list_item_accessible_text(item, title: str, description: str = ""):
    """为 QListWidgetItem 写入屏幕阅读器可读的标题与描述角色数据。"""
    clean_title = (title or "").strip()
    clean_desc = (description or "").strip()
    if clean_title:
        item.setData(Qt.ItemDataRole.AccessibleTextRole, clean_title)
    if clean_desc:
        item.setData(Qt.ItemDataRole.AccessibleDescriptionRole, clean_desc)
    return item
