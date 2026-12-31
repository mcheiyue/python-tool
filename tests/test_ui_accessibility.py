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
    ImageLabel,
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
    "QTextBrowser",
    "QTableWidget",
    "DragDropListWidget",
    "ImageLabel",
}

# 离屏临时打印控件（不挂载到界面树，不接收键盘焦点或辅助技术访问）
OFFSCREEN_TEMP_CONTROL_ALLOWLIST = {
    ("ui/interfaces/text/markdown_interface.py", "export_file", "temp_browser"),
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
                if tname and (rel, node.name, tname) in OFFSCREEN_TEMP_CONTROL_ALLOWLIST:
                    continue
                if tname and tname not in annotated:
                    violations.append(f"{rel}:{sub.lineno} ({node.name}): {tname} = {ctor}(...)")
    return violations


def _find_unannounced_status_label_settext(path: Path) -> list[str]:
    """查找直接调用 status_label.setText(...) 的静默状态更新。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    try:
        rel = path.relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        rel = path.name
    violations: list[str] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr != "setText":
            continue
        receiver = node.func.value
        is_status_label = (
            (isinstance(receiver, ast.Name) and receiver.id == "status_label")
            or (isinstance(receiver, ast.Attribute) and receiver.attr == "status_label")
        )
        if is_status_label:
            violations.append(f"{rel}:{node.lineno}: status_label.setText(...)")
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
        lambda p: ImageLabel(p),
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


def test_ast_no_unannounced_status_label_settext_in_interfaces():
    """静态 AST 护栏：ui/interfaces/ 中禁止直接调用 status_label.setText(...)，应使用 set_status_text。"""
    violations: list[str] = []
    for path in sorted(INTERFACES_DIR.rglob("*.py")):
        if path.name == "__init__.py":
            continue
        violations.extend(_find_unannounced_status_label_settext(path))

    assert not violations, (
        "以下界面存在静默 status_label.setText(...) 调用（请改用 ui.widgets.notifications.set_status_text）:\n"
        + "\n".join(violations)
    )


def test_ast_status_label_guardrail_catches_silent_settext(tmp_path):
    """验证 AST 护栏能够准确捕获直接调用 self.status_label.setText(...) 的回归代码。"""
    sample = tmp_path / "dummy_interface.py"
    sample.write_text(
        "class Dummy:\n"
        "    def update(self):\n"
        "        self.status_label.setText('silent')\n",
        encoding="utf-8",
    )
    hits = _find_unannounced_status_label_settext(sample)
    assert len(hits) == 1
    assert "status_label.setText" in hits[0]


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
        assert "将多个 PDF 文件合并为一个" in feature_card.accessibleDescription()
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

        # MarkdownInterface: init_webview 后 QTextBrowser 必须设置无障碍名称与描述及焦点环样式
        md_page.init_webview()
        assert md_page.webview is not None
        assert md_page.webview.accessibleName()
        assert md_page.webview.accessibleDescription()
        assert "QTextBrowser:focus" in md_page.webview.styleSheet()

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


# ---------------------------------------------------------------------------
# 4. WCAG 2.2 SC 4.1.3 状态播报运行时验证（全部 8 个迁移界面）
# ---------------------------------------------------------------------------


def _capture_announcements(monkeypatch):
    """捕获 ui.widgets.notifications.announce_status 的所有播报调用，同时允许真实 InfoBar 不弹窗干扰。"""
    import ui.widgets.notifications as notif

    notif.clear_status_announce_throttle()
    notif.clear_active_error_banners()
    recorded: list[tuple[object, str, bool]] = []
    orig_announce = notif.announce_status

    def _spy(target, message, *, assertive=False):
        text = (message or "").strip()
        if text:
            recorded.append((target, text, bool(assertive)))
        return orig_announce(target, message, assertive=assertive)

    monkeypatch.setattr(notif, "announce_status", _spy)
    for mod_name in (
        "ui.interfaces.office.word_markdown_interface",
        "ui.interfaces.text.markdown_html_interface",
        "ui.interfaces.image.color_interface",
        "ui.interfaces.settings_interface",
        "ui.interfaces.office.ppt_image_interface",
        "ui.widgets.enhanced_progress",
    ):
        import importlib
        mod = importlib.import_module(mod_name)
        if hasattr(mod, "announce_status"):
            monkeypatch.setattr(mod, "announce_status", _spy)
    return recorded, notif


def test_word_markdown_and_markdown_html_status_announcements(qtbot, monkeypatch, tmp_path):
    """WordMarkdownInterface 与 MarkdownHtmlInterface 应播报校验、进度节流、完成及 Pandoc 状态且不抢占焦点。"""
    import ui.interfaces.office.word_markdown_interface as wm_mod
    import ui.interfaces.text.markdown_html_interface as mh_mod
    from core.external_tools.manager import ExternalToolManager

    callbacks = []

    class _ManualPandoc:
        name = "pandoc"

        def refresh_status_async(self, cb):
            callbacks.append(cb)
            return None

    manager = ExternalToolManager()
    monkeypatch.setattr(manager, "get_tool", lambda name: _ManualPandoc() if name == "pandoc" else None)

    recorded, notif = _capture_announcements(monkeypatch)
    fake_now = [100.0]
    monkeypatch.setattr(notif.time, "time", lambda: fake_now[0])

    # 1. WordMarkdownInterface
    wm_page = wm_mod.WordMarkdownInterface()
    qtbot.addWidget(wm_page)
    wm_page.show()
    wm_page.mode_combo.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is wm_page.mode_combo
    assert any("正在检测 Pandoc" in msg and not assertive for _, msg, assertive in recorded)

    # Pandoc 不可用 -> assertive 播报
    recorded.clear()
    callbacks[-1]({"installed": False, "disabled": False})
    assert any(assertive for _, _, assertive in recorded)

    # 空列表校验 -> warning 播报且不移动焦点
    recorded.clear()
    wm_page.start_convert()
    assert any("请先添加文件" in msg and not assertive for _, msg, assertive in recorded)
    assert QApplication.focusWidget() is wm_page.mode_combo

    # Pandoc 不可用时带文件转换 -> assertive 错误播报
    docx = tmp_path / "sample.docx"
    docx.write_bytes(b"docx")
    wm_page.add_dropped_files([str(docx)])
    recorded.clear()
    wm_page.start_convert()
    assert any("Pandoc 未安装" in msg and assertive for _, msg, assertive in recorded)

    # Pandoc 就绪 -> polite 播报
    recorded.clear()
    wm_page.update_pandoc_status()
    callbacks[-1]({"installed": True, "disabled": False})
    assert any("Pandoc 已就绪" in msg and not assertive for _, msg, assertive in recorded)

    # 进度节流 + 完成播报
    recorded.clear()
    wm_page.on_progress(1, 100, "a.docx")
    for i in range(2, 15):
        fake_now[0] += 0.05
        wm_page.on_progress(i, 100, f"f{i}.docx")
    assert len(recorded) == 1
    fake_now[0] += 3.5
    wm_page.on_progress(15, 100, "f15.docx")
    assert len(recorded) == 2

    recorded.clear()
    wm_page.on_finished(2, 0)
    assert any("任务完成" in msg and not assertive for _, msg, assertive in recorded)
    recorded.clear()
    wm_page.on_finished(0, 2)
    assert any("任务完成" in msg and assertive for _, msg, assertive in recorded)

    # 2. MarkdownHtmlInterface
    recorded.clear()
    mh_page = mh_mod.MarkdownHtmlInterface()
    qtbot.addWidget(mh_page)
    mh_page.show()
    mh_page.convert_btn.setFocus()
    QApplication.processEvents()
    assert any("正在检测 Pandoc" in msg for _, msg, _ in recorded)

    recorded.clear()
    callbacks[-1]({"installed": True, "disabled": False})
    assert any("已就绪" in msg and not assertive for _, msg, assertive in recorded)

    recorded.clear()
    mh_page.start_convert()
    assert any("请先添加文件" in msg and not assertive for _, msg, assertive in recorded)
    assert QApplication.focusWidget() is mh_page.convert_btn

    recorded.clear()
    mh_page.on_progress(1, 100, "a.md")
    for i in range(2, 15):
        fake_now[0] += 0.05
        mh_page.on_progress(i, 100, f"f{i}.md")
    assert len(recorded) == 1

    recorded.clear()
    mh_page.on_finished(1, 0)
    assert any("任务完成" in msg and not assertive for _, msg, assertive in recorded)


def test_batch_interfaces_tool_status_and_progress_start_announcements(qtbot, monkeypatch, tmp_path):
    """三个批量界面应播报工具状态（busy/ready/error），且 MarkdownPdfBatch 与 LibreOfficeBatch 应启动并显示进度条。"""
    import shutil
    import ui.interfaces.text.markdown_pdf_batch_interface as mdpdf_mod
    import ui.interfaces.pdf.pdf_compress_interface as compress_mod
    import ui.interfaces.office.libreoffice_batch_interface as lo_mod
    from core.external_tools.manager import ExternalToolManager

    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/xelatex" if cmd == "xelatex" else None)

    callbacks = {}

    class _ManualTool:
        def __init__(self, name):
            self.name = name

        def refresh_status_async(self, cb):
            callbacks.setdefault(self.name, []).append(cb)
            return None

    tools = {
        "pandoc": _ManualTool("pandoc"),
        "ghostscript": _ManualTool("ghostscript"),
        "libreoffice": _ManualTool("libreoffice"),
    }
    manager = ExternalToolManager()
    monkeypatch.setattr(manager, "get_tool", lambda name: tools.get(name))
    fake_container = SimpleNamespace(external_tool_manager=manager)
    for mod in (mdpdf_mod, compress_mod, lo_mod):
        monkeypatch.setattr(mod, "AppContainer", lambda: fake_container)

    started_threads = []

    class _FakeWorker:
        def __init__(self, *args, **kwargs):
            self.error = SimpleNamespace(connect=lambda cb: None)

        def start(self):
            started_threads.append(self)

        def isRunning(self):
            return False

    monkeypatch.setattr(mdpdf_mod, "WorkerThread", _FakeWorker)
    monkeypatch.setattr(lo_mod, "WorkerThread", _FakeWorker)

    recorded, _ = _capture_announcements(monkeypatch)

    # 1. PDFCompressInterface: busy -> ready -> error
    compress_page = compress_mod.PDFCompressInterface()
    qtbot.addWidget(compress_page)
    assert any("正在准备 Ghostscript" in msg and not assertive for _, msg, assertive in recorded)
    recorded.clear()
    callbacks["ghostscript"][-1]({"installed": True, "disabled": False, "source": "portable"})
    assert any("已就绪" in msg and not assertive for _, msg, assertive in recorded)
    recorded.clear()
    compress_page.check_gs_status()
    callbacks["ghostscript"][-1]({"installed": False, "disabled": False})
    assert any("缺少 Ghostscript" in msg and assertive for _, msg, assertive in recorded)

    # 2. MarkdownPdfBatchInterface: busy -> ready + start_conversion 启动并显示 progress
    fake_pandoc = tmp_path / "pandoc.exe"
    fake_pandoc.write_text("bin", encoding="utf-8")
    md_file = tmp_path / "doc.md"
    md_file.write_text("# hi", encoding="utf-8")

    recorded.clear()
    mdpdf_page = mdpdf_mod.MarkdownPdfBatchInterface()
    qtbot.addWidget(mdpdf_page)
    callbacks["pandoc"][-1]({"installed": True, "disabled": False, "source": "portable", "path": str(fake_pandoc)})
    assert any("已就绪" in msg and not assertive for _, msg, assertive in recorded)

    mdpdf_page.on_files_dropped([str(md_file)])
    recorded.clear()
    mdpdf_page.start_conversion()
    callbacks["pandoc"][-1]({"installed": True, "disabled": False, "path": str(fake_pandoc)})
    assert mdpdf_page.progress.progress_bar.maximum() == 1
    assert not mdpdf_page.progress.isHidden()
    assert any("开始处理" in msg and not assertive for _, msg, assertive in recorded)

    # 3. LibreOfficeBatchInterface: busy -> ready + start_conversion 启动并显示 progress
    docx_file = tmp_path / "doc.docx"
    docx_file.write_bytes(b"docx")

    recorded.clear()
    lo_page = lo_mod.LibreOfficeBatchInterface()
    qtbot.addWidget(lo_page)
    callbacks["libreoffice"][-1]({"installed": True, "disabled": False, "source": "system", "version": "7.6"})
    assert any("LibreOffice 已就绪" in msg and not assertive for _, msg, assertive in recorded)

    lo_page.on_files_dropped([str(docx_file)])
    recorded.clear()
    lo_page.start_conversion()
    callbacks["libreoffice"][-1]({"installed": True, "disabled": False})
    assert lo_page.progress.progress_bar.maximum() == 1
    assert not lo_page.progress.isHidden()
    assert any("开始处理" in msg and not assertive for _, msg, assertive in recorded)
    assert len(started_threads) == 2


def test_color_settings_and_ppt_image_status_announcements(qtbot, monkeypatch, tmp_path):
    """ColorInterface、SettingsInterface 与 PPTImageInterface 应播报加载、完成、工具刷新、节流进度与重启提示。"""
    import config.loader as loader_mod
    import core.external_tools.base as et_base
    import ui.interfaces.image.color_interface as color_mod
    import ui.interfaces.office.ppt_image_interface as ppt_mod
    import ui.interfaces.settings_interface as settings_mod

    monkeypatch.setattr(loader_mod, "get_data_root", lambda: tmp_path)
    loader_mod.ConfigLoader.clear_cache()

    recorded, notif = _capture_announcements(monkeypatch)
    fake_now = [300.0]
    monkeypatch.setattr(notif.time, "time", lambda: fake_now[0])

    # 1. ColorInterface
    class _StubWorker:
        def __init__(self, *args, **kwargs):
            self.error = SimpleNamespace(connect=lambda cb: None)

        def start(self):
            pass

    monkeypatch.setattr(color_mod, "WorkerThread", _StubWorker)
    color_page = color_mod.ColorInterface()
    qtbot.addWidget(color_page)
    color_page.show()
    color_page.slider.setFocus()
    QApplication.processEvents()

    recorded.clear()
    color_page.start_extraction(str(tmp_path / "img.png"))
    assert any("正在分析图片颜色" in msg and not assertive for _, msg, assertive in recorded)
    assert QApplication.focusWidget() is color_page.slider

    recorded.clear()
    color_page.on_finished(
        [{"hex": "#FF0000", "rgb": (255, 0, 0), "proportion": 0.6}, {"hex": "#00FF00", "rgb": (0, 255, 0), "proportion": 0.4}],
        "",
    )
    assert any("已提取 2 种主色调" in msg and not assertive for _, msg, assertive in recorded)
    assert QApplication.focusWidget() is color_page.slider

    # 2. SettingsInterface
    tool_callbacks = []

    class _FakeTool:
        name = "pandoc"
        display_name = "Pandoc"
        features = "Markdown 转换"
        download_url = "https://example.com"
        is_disabled = False

        def refresh_status_async(self, cb):
            tool_callbacks.append(cb)
            return None

        def clear_cache(self):
            pass

    fake_tool = _FakeTool()
    fake_mgr = SimpleNamespace(get_all=lambda: [fake_tool], get_tool=lambda n: fake_tool if n == "pandoc" else None)
    monkeypatch.setattr(settings_mod, "AppContainer", lambda: SimpleNamespace(external_tool_manager=fake_mgr))
    monkeypatch.setattr(settings_mod.SettingsInterface, "_manifest_entry", staticmethod(lambda name: {"version": "3.1"}))

    settings_page = settings_mod.SettingsInterface()
    qtbot.addWidget(settings_page)
    settings_page.show()
    settings_page.plugin_combo.setFocus()
    QApplication.processEvents()

    # 异步工具卡片就绪播报
    recorded.clear()
    tool_callbacks[-1]({"name": "pandoc", "display_name": "Pandoc", "features": "Markdown 转换", "download_url": "", "installed": True, "source": "portable"})
    assert any("Pandoc：已就绪 (便携版)" in msg and not assertive for _, msg, assertive in recorded)

    # 异步工具检测失败 -> assertive
    settings_page.refresh_tools_ui()
    recorded.clear()
    tool_callbacks[-1](None)
    assert any("检测失败" in msg and assertive for _, msg, assertive in recorded)

    # restart_hint 显示并播报，不移动焦点
    recorded.clear()
    settings_page.on_plugin_mode_changed(0)
    assert not settings_page.restart_hint.isHidden()
    assert any("需重启生效" in msg and not assertive for _, msg, assertive in recorded)
    assert QApplication.focusWidget() is settings_page.plugin_combo

    # _install_tool_async 下载进度节流播报
    progress_handlers = []
    finish_handlers = []

    class _FakeInstallWorker:
        def __init__(self, tool):
            self.signals = SimpleNamespace(
                progress=SimpleNamespace(connect=lambda cb: progress_handlers.append(cb)),
                finished=SimpleNamespace(connect=lambda cb: finish_handlers.append(cb)),
            )
            self.finished = SimpleNamespace(connect=lambda cb: None)

        def start(self):
            pass

    monkeypatch.setattr(et_base, "_ToolInstallWorker", _FakeInstallWorker)
    recorded.clear()
    settings_page._install_tool_async("pandoc")
    recorded.clear()  # 忽略初始 notify_info，仅检查进度节流
    progress_handlers[-1](1_000_000, 100_000_000)
    for mb in range(2, 15):
        fake_now[0] += 0.05
        progress_handlers[-1](mb * 1_000_000, 100_000_000)
    assert len(recorded) == 1
    fake_now[0] += 3.5
    progress_handlers[-1](16_000_000, 100_000_000)
    assert len(recorded) == 2

    # 3. PPTImageInterface
    monkeypatch.setattr(ppt_mod, "WorkerThread", _StubWorker)
    ppt_page = ppt_mod.PPTImageInterface()
    qtbot.addWidget(ppt_page)
    ppt_file = tmp_path / "deck.pptx"
    ppt_file.write_bytes(b"pptx")
    ppt_page.on_files_dropped([str(ppt_file)])

    recorded.clear()
    ppt_page.start_export()
    assert any("开始导出 1 个 PPT 文件" in msg and not assertive for _, msg, assertive in recorded)

    recorded.clear()
    ppt_page.update_progress(1, 100, "slide 1")
    for i in range(2, 15):
        fake_now[0] += 0.05
        ppt_page.update_progress(i, 100, f"slide {i}")
    assert ppt_page.start_btn.text() == "处理中... 14/100"
    assert len(recorded) == 1
    fake_now[0] += 3.5
    ppt_page.update_progress(15, 100, "slide 15")
    assert len(recorded) == 2

    recorded.clear()
    ppt_page.on_finished(1, 0)
    assert any("成功处理 1 个文件" in msg and not assertive for _, msg, assertive in recorded)
    loader_mod.ConfigLoader.clear_cache()


# ---------------------------------------------------------------------------
# 5. 七视图局部无障碍修复回归测试（WCAG 2.2 SC 2.1.1 / 1.3.1 / 4.1.2）
# ---------------------------------------------------------------------------


def test_watermark_remove_keyboard_selection_and_dedup_preview(qtbot, monkeypatch, tmp_path):
    """WatermarkRemoveInterface 应支持方向键与回车更新预览，做好 None 防护且避免重复加载。"""
    from ui.interfaces.image.watermark_remove_interface import WatermarkRemoveInterface

    page = WatermarkRemoveInterface()
    qtbot.addWidget(page)
    page.show()

    previewed_paths = []
    orig_update_preview = page.update_preview

    def _spy_update_preview(path):
        previewed_paths.append(path)
        page._last_preview_path = path
        page._preview_request_id += 1

    monkeypatch.setattr(page, "update_preview", _spy_update_preview)
    assert orig_update_preview is not None

    img1 = str(tmp_path / "a.png")
    img2 = str(tmp_path / "b.png")
    page.on_files_dropped([img1, img2])
    assert previewed_paths == [img1]

    # 方向键下移 -> currentItemChanged 触发新预览
    page.list_widget.setFocus()
    QApplication.processEvents()
    qtbot.keyClick(page.list_widget, Qt.Key.Key_Down)
    QApplication.processEvents()
    assert page.list_widget.currentRow() == 1
    assert previewed_paths == [img1, img2]

    # 对同一项触发鼠标点击信号 -> 不应重复加载
    page.list_widget.itemClicked.emit(page.list_widget.item(1))
    assert previewed_paths == [img1, img2]

    # None 项防御检查
    page.on_current_item_changed(None, None)
    page.on_item_clicked(None)
    page.on_item_activated(None)
    assert previewed_paths == [img1, img2]

    # clear_files 重置记录后，通过 itemActivated（回车）重新触发预览
    page.clear_files()
    assert page._last_preview_path is None
    page.list_widget.add_files([img1, img2])
    page.list_widget.itemActivated.emit(page.list_widget.item(1))
    assert previewed_paths == [img1, img2, img2]


def test_libreoffice_batch_format_combo_non_selectable_separators_and_userdata(qtbot, monkeypatch):
    """LibreOfficeBatchInterface 格式下拉框分隔符不可选中、键盘与滚轮跳过分隔符，且通过 userData 返回格式。"""
    from PyQt6.QtCore import QPoint, QPointF
    from PyQt6.QtGui import QWheelEvent
    import ui.interfaces.office.libreoffice_batch_interface as lo_mod

    class _StubTool:
        name = "libreoffice"

        def refresh_status_async(self, cb):
            return None

    fake_mgr = SimpleNamespace(get_tool=lambda name: _StubTool() if name == "libreoffice" else None)
    monkeypatch.setattr(lo_mod, "AppContainer", lambda: SimpleNamespace(external_tool_manager=fake_mgr))

    page = lo_mod.LibreOfficeBatchInterface()
    qtbot.addWidget(page)
    page.show()
    combo = page.format_combo

    # 确认不再包含短横线分隔项，且所有有效项均有 userData
    separator_indices = []
    for i in range(combo.count()):
        assert "─" not in combo.itemText(i)
        if combo.isSeparator(i):
            separator_indices.append(i)
            assert not combo.items[i].isEnabled
            assert combo.itemData(i) is None
        else:
            assert combo.items[i].isEnabled
            assert isinstance(combo.itemData(i), str) and combo.itemData(i)

    assert len(separator_indices) == len(page.FORMAT_GROUPS) - 1
    first_sep = separator_indices[0]

    # 直接 setCurrentIndex 到分隔符应被拒绝
    combo.setCurrentIndex(first_sep - 1)
    assert page._get_selected_format() == "txt"
    combo.setCurrentIndex(first_sep)
    assert combo.currentIndex() == first_sep - 1
    assert page._get_selected_format() == "txt"

    # 键盘向下键跳过分隔符，落到下一组首项 xlsx
    combo.setFocus()
    QApplication.processEvents()
    qtbot.keyClick(combo, Qt.Key.Key_Down)
    assert combo.currentIndex() == first_sep + 1
    assert page._get_selected_format() == "xlsx"

    # 键盘向上键跳过分隔符，回到上一组末项 txt
    qtbot.keyClick(combo, Qt.Key.Key_Up)
    assert combo.currentIndex() == first_sep - 1
    assert page._get_selected_format() == "txt"

    # 滚轮向下滚动跳过分隔符，落到 xlsx
    wheel_down = QWheelEvent(
        QPointF(10, 10),
        QPointF(10, 10),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(combo, wheel_down)
    assert combo.currentIndex() == first_sep + 1
    assert page._get_selected_format() == "xlsx"

    # 下拉菜单中的分隔符应为不可选中的 NoItemFlags 项
    combo._showComboMenu()
    try:
        assert combo.dropMenu is not None
        menu_items = [combo.dropMenu.view.item(i) for i in range(combo.dropMenu.view.count())]
        sep_menu_items = [it for it in menu_items if it.data(Qt.ItemDataRole.DecorationRole) == "seperator"]
        assert len(sep_menu_items) == len(separator_indices)
        for it in sep_menu_items:
            assert it.flags() == Qt.ItemFlag.NoItemFlags
    finally:
        combo._closeComboMenu()
        QApplication.processEvents()


def test_pdf_split_and_code_extract_browse_buttons_have_distinct_accessible_names(qapp):
    """PDFSplitInterface 与 CodeExtractInterface 的多个“浏览”按钮应具备区分性的 accessibleName。"""
    from ui.interfaces.pdf.pdf_split_interface import PDFSplitInterface
    from ui.interfaces.text.code_extract_interface import CodeExtractInterface

    pdf_split = PDFSplitInterface()
    code_ext = CodeExtractInterface()
    try:
        assert pdf_split.file_btn.accessibleName()
        assert pdf_split.out_btn.accessibleName()
        assert pdf_split.file_btn.accessibleName() != pdf_split.out_btn.accessibleName()
        assert pdf_split.file_btn.accessibleName() != "浏览"
        assert pdf_split.out_btn.accessibleName() != "浏览"

        assert code_ext.dir_btn.accessibleName()
        assert code_ext.out_btn.accessibleName()
        assert code_ext.dir_btn.accessibleName() != code_ext.out_btn.accessibleName()
        assert code_ext.dir_btn.accessibleName() != "浏览"
        assert code_ext.out_btn.accessibleName() != "浏览"
    finally:
        pdf_split.deleteLater()
        code_ext.deleteLater()
        QApplication.processEvents()


@pytest.mark.parametrize(
    "iface_path,cls_name,other_widget_attr",
    [
        ("ui.interfaces.image.image_convert_interface", "ImageConvertInterface", "format_combo"),
        ("ui.interfaces.image.image_vector_interface", "ImageVectorInterface", "mode_combo"),
    ],
)
def test_image_interfaces_scope_delete_shortcut_to_list_widget(qtbot, iface_path, cls_name, other_widget_attr):
    """ImageConvertInterface 与 ImageVectorInterface 的 Delete 快捷键仅应作用于 list_widget 及其子控件。"""
    import importlib

    mod = importlib.import_module(iface_path)
    page = getattr(mod, cls_name)()
    qtbot.addWidget(page)
    page.show()

    assert page.del_action.shortcutContext() == Qt.ShortcutContext.WidgetWithChildrenShortcut
    assert page.del_action in page.list_widget.actions()
    assert page.del_action not in page.actions()

    page.on_files_dropped(["/tmp/first.png", "/tmp/second.png"])
    page.list_widget.setCurrentRow(0)
    page.list_widget.item(0).setSelected(True)

    # 焦点在列表外的其他控件上时，按 Delete 不得删除列表项
    other_widget = getattr(page, other_widget_attr)
    other_widget.setFocus()
    QApplication.processEvents()
    qtbot.keyClick(other_widget, Qt.Key.Key_Delete)
    QApplication.processEvents()
    assert page.list_widget.count() == 2

    # 焦点回到 list_widget 时，按 Delete 正常移除选中项
    page.list_widget.setFocus()
    QApplication.processEvents()
    qtbot.keyClick(page.list_widget, Qt.Key.Key_Delete)
    QApplication.processEvents()
    assert page.list_widget.count() == 1


# ---------------------------------------------------------------------------
# 6. 图片预览控件动态文本替代回归测试（WCAG 2.2 SC 1.1.1 / G94 / F30 & F65）
# ---------------------------------------------------------------------------


def test_clipboard_interface_preview_accessible_metadata_lifecycle(qapp, monkeypatch):
    """ClipboardInterface.preview_label 应具备初始无障碍元数据，并在加载、错误与清空时动态更新。"""
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QColor, QImage
    import ui.interfaces.utils.clipboard_interface as cb_mod

    monkeypatch.setattr(cb_mod.QTimer, "singleShot", lambda *a, **k: None)
    monkeypatch.setattr(cb_mod, "notify_warning", lambda *a, **k: None)
    monkeypatch.setattr(cb_mod, "notify_error", lambda *a, **k: None)

    page = cb_mod.ClipboardInterface()
    try:
        # 初始空状态元数据
        assert page.preview_label.accessibleName() == "剪贴板图片预览"
        init_desc = page.preview_label.accessibleDescription()
        assert init_desc == "暂无剪贴板图片预览"

        # 加载图片：描述应包含预览用途与像素尺寸
        qimg = QImage(320, 240, QImage.Format.Format_ARGB32)
        qimg.fill(QColor(12, 34, 56, 255))
        monkeypatch.setattr(page.handler, "get_qimage", lambda: qimg)
        page.refresh_preview()

        assert page.preview_label.accessibleName() == "剪贴板图片预览"
        loaded_desc = page.preview_label.accessibleDescription()
        assert "剪贴板图片预览" in loaded_desc
        assert "320×240" in loaded_desc
        assert "像素" in loaded_desc

        # 读取失败：非空中文错误描述覆盖旧尺寸
        def _raise_clipboard_err():
            raise RuntimeError("剪贴板访问失败")

        monkeypatch.setattr(page.handler, "get_qimage", _raise_clipboard_err)
        page.refresh_preview()

        error_desc = page.preview_label.accessibleDescription()
        assert error_desc
        assert "失败" in error_desc
        assert "320×240" not in error_desc

        # 清空/无图片：非空中文空状态描述覆盖旧状态
        monkeypatch.setattr(page.handler, "get_qimage", lambda: None)
        page.refresh_preview()

        empty_desc = page.preview_label.accessibleDescription()
        assert empty_desc == "暂无剪贴板图片预览"
        assert "失败" not in empty_desc
        assert "320×240" not in empty_desc
    finally:
        page.close()
        page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()


def test_watermark_remove_preview_accessible_metadata_and_stale_request_guard(qapp, monkeypatch, tmp_path):
    """WatermarkRemoveInterface 预览控件应绑定 buddy、同步加载/错误/清空描述，且忽略过期请求回调。"""
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QColor, QImage
    import ui.interfaces.image.watermark_remove_interface as wm_mod

    # 阻止后台线程池实际执行，由测试确定性地驱动回调与过期 request_id
    monkeypatch.setattr(wm_mod.PoolTask, "start", lambda self, pool: None)

    page = wm_mod.WatermarkRemoveInterface()
    try:
        # 初始 buddy 关联与空状态元数据
        assert page.original_label.buddy() is page.original_image
        assert page.processed_label.buddy() is page.processed_image
        assert page.original_image.accessibleName() == "原图预览"
        assert page.processed_image.accessibleName() == "去水印效果预览"
        assert page.original_image.accessibleDescription()
        assert page.processed_image.accessibleDescription()
        assert "暂无原图预览" in page.original_image.accessibleDescription()
        assert "暂无去水印效果预览" in page.processed_image.accessibleDescription()

        # 加载第一张图片：描述包含预览角色、文件名和像素尺寸，非裸文件名
        first_path = tmp_path / "photo_a.png"
        page.update_preview(str(first_path))
        req1 = page._preview_request_id

        qim1 = QImage(160, 120, QImage.Format.Format_RGBA8888)
        qim1.fill(QColor(80, 120, 160, 255))
        page._on_preview_ready(req1, qim1, qim1, 800, 600)

        orig_desc1 = page.original_image.accessibleDescription()
        proc_desc1 = page.processed_image.accessibleDescription()
        assert "原图预览" in orig_desc1
        assert "photo_a.png" in orig_desc1
        assert "800×600" in orig_desc1
        assert orig_desc1 != "photo_a.png"

        assert "去水印效果预览" in proc_desc1
        assert "photo_a.png" in proc_desc1
        assert "800×600" in proc_desc1
        assert proc_desc1 != "photo_a.png"
        assert orig_desc1 != proc_desc1

        # 切换到第二张图片并完成加载
        second_path = tmp_path / "photo_b.webp"
        page.update_preview(str(second_path))
        req2 = page._preview_request_id
        assert req2 > req1

        qim2 = QImage(200, 150, QImage.Format.Format_RGBA8888)
        qim2.fill(QColor(20, 180, 90, 255))
        page._on_preview_ready(req2, qim2, qim2, 1024, 768)

        orig_desc2 = page.original_image.accessibleDescription()
        proc_desc2 = page.processed_image.accessibleDescription()
        assert "photo_b.webp" in orig_desc2 and "1024×768" in orig_desc2
        assert "photo_b.webp" in proc_desc2 and "1024×768" in proc_desc2

        # 过期的 req1 成功/失败回调均不得覆盖当前 req2 的描述
        page._on_preview_ready(req1, qim1, qim1, 800, 600)
        page._on_preview_error(req1, "stale error")
        assert page.original_image.accessibleDescription() == orig_desc2
        assert page.processed_image.accessibleDescription() == proc_desc2

        # 当前活跃请求失败：以非空中文错误描述覆盖旧尺寸
        page._on_preview_error(req2, "corrupt image")
        orig_err = page.original_image.accessibleDescription()
        proc_err = page.processed_image.accessibleDescription()
        assert orig_err and "失败" in orig_err and "1024×768" not in orig_err
        assert proc_err and "失败" in proc_err and "1024×768" not in proc_err

        # 清空列表：以非空中文空状态文本覆盖错误描述，且过期 req2 回调不得覆盖清空状态
        page.clear_files()
        orig_empty = page.original_image.accessibleDescription()
        proc_empty = page.processed_image.accessibleDescription()
        assert "暂无原图预览" in orig_empty and "失败" not in orig_empty
        assert "暂无去水印效果预览" in proc_empty and "失败" not in proc_empty

        page._on_preview_ready(req2, qim2, qim2, 1024, 768)
        page._on_preview_error(req2, "late error after clear")
        assert page.original_image.accessibleDescription() == orig_empty
        assert page.processed_image.accessibleDescription() == proc_empty
    finally:
        page.close()
        page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()


# ---------------------------------------------------------------------------
# 7. WCAG 2.2 SC 2.1.2 无键盘陷阱回归测试（Markdown 编辑器与批量重命名表格）
# ---------------------------------------------------------------------------


def test_markdown_editor_tab_and_shift_tab_exit_focus_without_inserting_tab(qtbot):
    """MarkdownInterface.editor 应启用 tabChangesFocus，Tab/Shift+Tab 在 init_webview 前后均可移出焦点且不插入制表符。"""
    from PyQt6.QtCore import QEvent
    from ui.interfaces.text.markdown_interface import MarkdownInterface

    stub_plugin_mgr = SimpleNamespace(get_preferred_plugin=lambda *a, **k: None)
    stub_container = SimpleNamespace(
        plugin_manager=stub_plugin_mgr,
        config=None,
        external_tool_manager=None,
    )

    md_page = MarkdownInterface(container=stub_container)
    qtbot.addWidget(md_page)
    md_page.show()
    QApplication.processEvents()

    assert md_page.editor.tabChangesFocus() is True

    initial_text = md_page.editor.toPlainText()
    assert "\t" not in initial_text

    def _tab_until(target, max_steps=6):
        """从当前焦点连续按 Tab，确认可在有限步数内到达目标控件（兼容 QFluentWidgets 内部滚动条子控件）。"""
        for _ in range(max_steps):
            current = QApplication.focusWidget()
            assert current is not None
            qtbot.keyClick(current, Qt.Key.Key_Tab)
            QApplication.processEvents()
            if QApplication.focusWidget() is target:
                return True
        return False

    # 1. init_webview() 之前：Tab 立即移出 editor 并可到达 load_btn，Shift+Tab 回退到工具栏，均不插入 \t
    md_page.editor.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is md_page.editor

    qtbot.keyClick(md_page.editor, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert QApplication.focusWidget() is not md_page.editor
    assert md_page.editor.toPlainText() == initial_text
    assert "\t" not in md_page.editor.toPlainText()
    if QApplication.focusWidget() is not md_page.load_btn:
        assert _tab_until(md_page.load_btn)

    md_page.editor.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is md_page.editor

    qtbot.keyClick(md_page.editor, Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier)
    QApplication.processEvents()
    assert QApplication.focusWidget() is md_page.export_btn
    assert md_page.editor.toPlainText() == initial_text
    assert "\t" not in md_page.editor.toPlainText()

    # 2. init_webview() 之后：Tab 立即移出 editor 并可到达 webview，Shift+Tab 回退到工具栏，均不插入 \t
    md_page.init_webview()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()
    assert md_page.webview is not None

    md_page.editor.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is md_page.editor

    qtbot.keyClick(md_page.editor, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert QApplication.focusWidget() is not md_page.editor
    assert md_page.editor.toPlainText() == initial_text
    assert "\t" not in md_page.editor.toPlainText()
    if QApplication.focusWidget() is not md_page.webview:
        assert _tab_until(md_page.webview)

    md_page.editor.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is md_page.editor

    qtbot.keyClick(md_page.editor, Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier)
    QApplication.processEvents()
    assert QApplication.focusWidget() is md_page.export_btn
    assert md_page.editor.toPlainText() == initial_text
    assert "\t" not in md_page.editor.toPlainText()


def test_batch_rename_table_tab_exits_to_execute_btn_and_arrows_navigate_rows(qtbot, monkeypatch, tmp_path):
    """BatchRenameInterface.table 应关闭 tabKeyNavigation，单次 Tab 退出到 execute_btn 且 Down 仍可切换行。"""
    import ui.interfaces.utils.batch_rename_interface as mod

    monkeypatch.setattr(mod, "notify_success", lambda *a, **kw: None)
    monkeypatch.setattr(mod, "notify_warning", lambda *a, **kw: None)
    monkeypatch.setattr(mod, "notify_error", lambda *a, **kw: None)
    monkeypatch.setattr(mod, "notify_info", lambda *a, **kw: None)

    page = mod.BatchRenameInterface()
    qtbot.addWidget(page)
    page.show()
    QApplication.processEvents()

    assert page.table.tabKeyNavigation() is False

    files = []
    for name in ("a.txt", "b.txt", "c.txt"):
        p = tmp_path / name
        p.write_text("data", encoding="utf-8")
        files.append(str(p))

    page.on_files_added(files)
    page.preview_rename()
    qtbot.waitUntil(lambda: not page._is_previewing, timeout=5000)
    assert page.table.rowCount() == 3
    assert page.execute_btn.isEnabled() is True

    page.table.setFocus()
    page.table.setCurrentCell(0, 0)
    QApplication.processEvents()
    assert QApplication.focusWidget() is page.table
    assert page.table.currentRow() == 0

    # Down 方向键仍可在表格行间正常导航
    qtbot.keyClick(page.table, Qt.Key.Key_Down)
    QApplication.processEvents()
    assert page.table.currentRow() == 1
    assert QApplication.focusWidget() is page.table

    # 单次 Tab 直接退出表格，将焦点移动到 execute_btn
    qtbot.keyClick(page.table, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert QApplication.focusWidget() is page.execute_btn



