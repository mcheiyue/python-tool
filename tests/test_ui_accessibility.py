"""UI 无障碍元数据单元测试、AST 回归护栏与 headless qapp 运行时断言。

护栏规则：
- 静态 AST 检查：ui/interfaces/ 与 ui/main_window.py 中所有交互控件在构造所在函数内必须
  绑定无障碍元数据（apply_accessible_metadata / bind_label / setAccessibleName）。
- 自定义组件检查：ui/widgets/ 中自定义交互组件必须暴露无障碍名称/描述或列表项无障碍角色。
- 运行时检查：验证 QFluentWidgets 子类不会覆盖 accessibleName/accessibleDescription，
  验证 SearchResultPopup、DragDropListWidget、ColorBar 等动态同步逻辑及关键界面绑定。
"""

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QLabel, QListWidgetItem, QWidget
from qfluentwidgets import (
    BodyLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    LineEdit,
    RadioButton,
    SearchLineEdit,
    Slider,
    SpinBox,
    TextEdit,
    ToolButton,
)

from core.utils.fuzzy_search import SearchResult
from ui.accessibility import (
    apply_accessible_metadata,
    bind_label,
    set_list_item_accessible_text,
)
from ui.widgets.color_bar import ColorBar
from ui.widgets.color_card import ColorCard
from ui.widgets.drag_drop_list import DragDropListWidget
from ui.widgets.drop_image import DropImageWidget
from ui.widgets.feature_card import FeatureCard
from ui.widgets.search_popup import SearchResultItem, SearchResultPopup

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = PROJECT_ROOT / "ui"
INTERFACES_DIR = UI_DIR / "interfaces"

# 需要显式无障碍元数据的交互控件类型
TRACKED_CONTROL_TYPES = {
    "ToolButton",
    "TransparentToolButton",
    "PrimaryToolButton",
    "ComboBox",
    "LineEdit",
    "SearchLineEdit",
    "NavigationSearchLineEdit",
    "SpinBox",
    "DoubleSpinBox",
    "Slider",
    "CheckBox",
    "QCheckBox",
    "RadioButton",
    "TextEdit",
    "PlainTextEdit",
    "QTableWidget",
    "DragDropListWidget",
}

CUSTOM_WIDGET_FILES = [
    "ui/widgets/drag_drop_list.py",
    "ui/widgets/color_bar.py",
    "ui/widgets/color_card.py",
    "ui/widgets/drop_image.py",
    "ui/widgets/feature_card.py",
    "ui/widgets/search_popup.py",
]


def _target_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f"{node.value.id}.{node.attr}"
    return None


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _collect_annotated_targets(func_node: ast.AST) -> set[str]:
    """收集函数体内通过无障碍辅助函数或 setAccessibleName 标注过的控件名。"""
    annotated: set[str] = set()
    for node in ast.walk(func_node):
        if not isinstance(node, ast.Call):
            continue
        cname = _call_name(node)
        if cname == "apply_accessible_metadata" and node.args:
            target = _target_name(node.args[0])
            if target:
                annotated.add(target)
        elif cname == "bind_label" and len(node.args) >= 2:
            target = _target_name(node.args[1])
            if target:
                annotated.add(target)
        elif cname == "setAccessibleName" and isinstance(node.func, ast.Attribute):
            target = _target_name(node.func.value)
            if target:
                annotated.add(target)
    return annotated


def _find_unannotated_controls(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    rel = path.relative_to(PROJECT_ROOT).as_posix()
    violations: list[str] = []

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        annotated = _collect_annotated_targets(node)
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Assign) or not isinstance(sub.value, ast.Call):
                continue
            ctor = _call_name(sub.value)
            if ctor not in TRACKED_CONTROL_TYPES:
                continue
            for tgt in sub.targets:
                tname = _target_name(tgt)
                if tname and tname not in annotated:
                    violations.append(f"{rel}:{sub.lineno} ({node.name}): {tname} = {ctor}(...)")
    return violations


# ---------------------------------------------------------------------------
# 1. ui/accessibility.py 单元测试 & QFluentWidgets 兼容性验证
# ---------------------------------------------------------------------------


def test_apply_accessible_metadata_sets_and_strips_values(qapp):
    widget = QWidget()
    try:
        ret = apply_accessible_metadata(widget, "  测试按钮  ", "  用于测试无障碍元数据  ")
        assert ret is widget
        assert widget.accessibleName() == "测试按钮"
        assert widget.accessibleDescription() == "用于测试无障碍元数据"
    finally:
        widget.deleteLater()


def test_bind_label_sets_buddy_and_cleans_colon(qapp):
    parent = QWidget()
    try:
        label = BodyLabel("输出格式:", parent)
        combo = ComboBox(parent)
        ret = bind_label(label, combo, description="选择目标格式")
        assert ret is combo
        assert label.buddy() is combo
        assert combo.accessibleName() == "输出格式"
        assert combo.accessibleDescription() == "选择目标格式"

        # 显式 name 覆盖标签文本，同时支持全角冒号清理
        label_cn = QLabel("质量：", parent)
        slider = Slider(Qt.Orientation.Horizontal, parent)
        bind_label(label_cn, slider)
        assert label_cn.buddy() is slider
        assert slider.accessibleName() == "质量"

        label_override = BodyLabel("提取数量: 8", parent)
        slider2 = Slider(Qt.Orientation.Horizontal, parent)
        bind_label(label_override, slider2, name="提取数量")
        assert label_override.buddy() is slider2
        assert slider2.accessibleName() == "提取数量"
    finally:
        parent.deleteLater()


def test_set_list_item_accessible_text(qapp):
    item = QListWidgetItem()
    ret = set_list_item_accessible_text(item, "  PDF 合并  ", "  将多个 PDF 合并为一个  ")
    assert ret is item
    assert item.data(Qt.ItemDataRole.AccessibleTextRole) == "PDF 合并"
    assert item.data(Qt.ItemDataRole.AccessibleDescriptionRole) == "将多个 PDF 合并为一个"


@pytest.mark.parametrize(
    "factory",
    [
        lambda p: ToolButton(FIF.SYNC, p),
        lambda p: ComboBox(p),
        lambda p: LineEdit(p),
        lambda p: SearchLineEdit(p),
        lambda p: SpinBox(p),
        lambda p: Slider(Qt.Orientation.Horizontal, p),
        lambda p: CheckBox("选项", p),
        lambda p: RadioButton("单选", p),
        lambda p: TextEdit(p),
    ],
)
def test_qfluentwidgets_retain_accessible_metadata(qapp, factory):
    """确保 QFluentWidgets 子类不会覆盖通过 Qt API 写入的无障碍名称与描述。"""
    parent = QWidget()
    try:
        widget = factory(parent)
        apply_accessible_metadata(widget, "控件名称", "控件说明")
        assert widget.accessibleName() == "控件名称"
        assert widget.accessibleDescription() == "控件说明"
    finally:
        parent.deleteLater()


# ---------------------------------------------------------------------------
# 2. 静态 AST 回归护栏
# ---------------------------------------------------------------------------


def test_ast_all_interface_and_main_window_controls_have_accessible_metadata():
    """静态 AST 护栏：ui/interfaces/ 与 ui/main_window.py 中所有交互控件必须标注无障碍元数据。"""
    files = sorted(INTERFACES_DIR.rglob("*.py")) + [UI_DIR / "main_window.py"]
    violations: list[str] = []
    for path in files:
        if path.name == "__init__.py":
            continue
        violations.extend(_find_unannotated_controls(path))

    assert not violations, (
        "以下交互控件缺少无障碍元数据（请调用 apply_accessible_metadata 或 bind_label）:\n"
        + "\n".join(violations)
    )


def test_ast_custom_widgets_declare_accessibility_helpers():
    """静态 AST 护栏：所有自定义交互组件必须调用无障碍元数据辅助函数。"""
    missing = []
    for rel_path in CUSTOM_WIDGET_FILES:
        path = PROJECT_ROOT / rel_path
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        calls = {
            _call_name(node)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
        }
        if not (calls & {"apply_accessible_metadata", "set_list_item_accessible_text", "setAccessibleName"}):
            missing.append(rel_path)

    assert not missing, "以下自定义组件未设置无障碍元数据:\n" + "\n".join(missing)


# ---------------------------------------------------------------------------
# 3. Headless qapp 自定义组件与界面运行时断言
# ---------------------------------------------------------------------------


def test_search_result_popup_exposes_accessible_item_roles(qapp):
    popup = SearchResultPopup()
    results = [
        SearchResult(name="PDF 合并", description="将多个 PDF 文件合并为一个", score=100, match_type="exact"),
        SearchResult(name="图片取色", description="提取图片中的主要颜色", score=80, match_type="desc"),
    ]
    try:
        assert popup.accessibleName()
        popup.show_results(results, icons={}, parent_width=320)
        assert popup.count() == 2

        for idx, res in enumerate(results):
            item = popup.item(idx)
            assert item.data(Qt.ItemDataRole.AccessibleTextRole) == res.name
            assert item.data(Qt.ItemDataRole.AccessibleDescriptionRole) == res.description
            widget = popup.itemWidget(item)
            assert isinstance(widget, SearchResultItem)
            assert widget.accessibleName() == res.name
            assert widget.accessibleDescription() == res.description
    finally:
        popup.deleteLater()
        QApplication.processEvents()


def test_drag_drop_list_syncs_placeholder_to_accessible_description(qapp):
    widget = DragDropListWidget(placeholder_text="拖拽 PDF 文件到此处")
    try:
        assert widget.accessibleName()
        assert widget.accessibleDescription() == "拖拽 PDF 文件到此处"

        widget.setPlaceholderText("拖拽 Markdown 文件到此处")
        assert widget.accessibleDescription() == "拖拽 Markdown 文件到此处"

        widget.setPlaceholderText("")
        assert widget.accessibleDescription() == ""
    finally:
        widget.deleteLater()


def test_color_bar_exposes_swatch_hex_and_percentages(qapp):
    bar = ColorBar()
    try:
        assert bar.accessibleName()
        assert bar.accessibleDescription()

        swatches = [
            {"hex": "#FF0000", "proportion": 0.625},
            {"hex": "#00FF00", "proportion": 0.375},
        ]
        bar.set_colors(swatches)
        desc = bar.accessibleDescription()
        assert "#FF0000" in desc
        assert "62.5%" in desc
        assert "#00FF00" in desc
        assert "37.5%" in desc
    finally:
        bar.deleteLater()


def test_custom_interactive_cards_and_drop_zone_expose_accessible_metadata(qapp):
    color_card = ColorCard({"hex": "#1A2B3C", "proportion": 0.4})
    drop_image = DropImageWidget()
    feature_card = FeatureCard(
        icon_path="",
        title="PDF 合并",
        description="将多个 PDF 文件合并为一个",
    )
    try:
        assert "#1A2B3C" in color_card.accessibleName()
        assert "40.0%" in color_card.accessibleName()
        assert color_card.accessibleDescription()

        assert drop_image.accessibleName()
        assert "拖拽图片" in drop_image.accessibleDescription()

        assert feature_card.accessibleName() == "PDF 合并"
        assert feature_card.accessibleDescription() == "将多个 PDF 文件合并为一个"
    finally:
        color_card.deleteLater()
        drop_image.deleteLater()
        feature_card.deleteLater()


def test_pdf_merge_interface_icon_buttons_and_form_metadata(qapp):
    from ui.interfaces.pdf.pdf_merge_interface import PDFMergeInterface

    page = PDFMergeInterface()
    try:
        for btn in (page.up_btn, page.down_btn, page.remove_btn):
            assert btn.accessibleName()
            assert btn.accessibleDescription()
        assert page.out_label.buddy() is page.out_edit
        assert page.out_edit.accessibleName() == "输出文件"
        assert page.list_widget.accessibleName()
        assert page.log_text.accessibleName()
    finally:
        page.deleteLater()


def test_markdown_and_clipboard_interfaces_have_visible_bound_combo_labels(qapp):
    from ui.interfaces.text.markdown_interface import MarkdownInterface
    from ui.interfaces.utils.clipboard_interface import ClipboardInterface

    stub_plugin_mgr = SimpleNamespace(get_preferred_plugin=lambda *a, **k: None)
    stub_container = SimpleNamespace(plugin_manager=stub_plugin_mgr, config=None, external_tool_manager=None)

    md_page = MarkdownInterface(container=stub_container)
    cb_page = ClipboardInterface()
    try:
        # MarkdownInterface: bg_combo & format_combo visible labels + buddy
        assert isinstance(md_page.bg_label, BodyLabel)
        assert md_page.bg_label.buddy() is md_page.bg_combo
        assert md_page.bg_combo.accessibleName() == "导出背景"

        assert isinstance(md_page.format_label, BodyLabel)
        assert md_page.format_label.buddy() is md_page.format_combo
        assert md_page.format_combo.accessibleName() == "导出格式"
        assert md_page.editor.accessibleName()

        # ClipboardInterface: save_fmt_combo visible label + buddy
        assert isinstance(cb_page.save_fmt_label, BodyLabel)
        assert cb_page.save_fmt_label.buddy() is cb_page.save_fmt_combo
        assert cb_page.save_fmt_combo.accessibleName() == "保存格式"
        assert cb_page.drop_area.accessibleName()
    finally:
        md_page.deleteLater()
        cb_page.deleteLater()
        QApplication.processEvents()


def test_additional_interfaces_runtime_buddy_and_names(qapp):
    from ui.interfaces.image.color_interface import ColorInterface
    from ui.interfaces.image.image_convert_interface import ImageConvertInterface
    from ui.interfaces.image.image_pdf_interface import ImagePdfInterface
    from ui.interfaces.image.image_vector_interface import ImageVectorInterface
    from ui.interfaces.pdf.pdf_render_interface import PDFRenderInterface
    from ui.interfaces.pdf.pdf_split_interface import PDFSplitInterface
    from ui.interfaces.text.code_extract_interface import CodeExtractInterface
    from ui.interfaces.utils.batch_rename_interface import BatchRenameInterface

    pages = [
        ColorInterface(),
        ImageConvertInterface(),
        ImagePdfInterface(),
        ImageVectorInterface(),
        PDFRenderInterface(),
        PDFSplitInterface(),
        CodeExtractInterface(),
        BatchRenameInterface(),
    ]
    try:
        color_p, img_conv, img_pdf, img_vec, pdf_render, pdf_split, code_ext, batch_ren = pages

        assert color_p.slider_label.buddy() is color_p.slider
        assert color_p.slider.accessibleName() == "提取数量"

        assert img_conv.format_label.buddy() is img_conv.format_combo
        assert img_conv.quality_label.buddy() is img_conv.quality_slider
        assert img_conv.rotate_label.buddy() is img_conv.rotate_combo
        assert img_conv.flip_label.buddy() is img_conv.flip_combo

        assert img_pdf.mode_label.buddy() is img_pdf.merge_radio
        assert img_pdf.single_radio.accessibleName()

        assert img_vec.mode_label.buddy() is img_vec.mode_combo
        assert img_vec.colormode_label.buddy() is img_vec.colormode_combo
        assert img_vec.speckle_label.buddy() is img_vec.speckle_slider
        assert img_vec.hierarchical_chk.accessibleName()

        assert pdf_render.dpi_label.buddy() is pdf_render.dpi_combo
        assert pdf_render.format_label.buddy() is pdf_render.format_combo
        assert pdf_render.range_label.buddy() is pdf_render.range_combo
        assert pdf_render.start_page_spin.accessibleName()
        assert pdf_render.end_page_spin.accessibleName()
        assert pdf_render.out_label.buddy() is pdf_render.out_edit

        assert pdf_split.file_label.buddy() is pdf_split.file_edit
        assert pdf_split.range_label.buddy() is pdf_split.range_edit
        assert pdf_split.out_label.buddy() is pdf_split.out_edit

        assert code_ext.dir_label.buddy() is code_ext.dir_edit
        assert code_ext.ext_label.buddy() is code_ext.ext_edit
        assert code_ext.out_label.buddy() is code_ext.out_edit

        assert batch_ren.template_label.buddy() is batch_ren.template_edit
        assert batch_ren.index_label.buddy() is batch_ren.index_edit
        assert batch_ren.table.accessibleName()
    finally:
        for page in pages:
            page.deleteLater()
        QApplication.processEvents()
