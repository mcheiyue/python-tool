"""Tests for DragDropListWidget focus visibility, keyboard/button reordering, busy-state blocking,
and ImagePdfInterface / PDFMergeInterface integration."""

from pathlib import Path
from threading import Event
from unittest.mock import MagicMock

from PIL import Image
from pypdf import PdfReader, PdfWriter
from PyQt6.QtCore import QMimeData, Qt, QUrl
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget
from qfluentwidgets import LineEdit, Theme, setTheme

from ui.design_system import Colors, contrast_ratio
from ui.widgets.drag_drop_list import DragDropListWidget, ListReorderToolbar


# ---------------------------------------------------------------------------
# 1. Focus indicator styles & theme contrast
# ---------------------------------------------------------------------------


def test_focus_border_styles_and_theme_switching(qapp):
    """DragDropListWidget exposes high-contrast 2px :focus borders in light and dark themes."""
    setTheme(Theme.LIGHT)
    QApplication.processEvents()
    widget = DragDropListWidget()
    try:
        light_qss = widget.styleSheet()
        assert "QListWidget:focus" in light_qss
        assert "QListWidget::item:focus" in light_qss
        assert f"border: 2px solid {Colors.FOCUS_RING_LIGHT}" in light_qss
        assert contrast_ratio(Colors.FOCUS_RING_LIGHT, Colors.SURFACE_CARD_LIGHT) >= 3.0
        assert contrast_ratio(Colors.FOCUS_RING_LIGHT, "#F3F3F3") >= 3.0

        setTheme(Theme.DARK)
        QApplication.processEvents()
        dark_qss = widget.styleSheet()
        assert "QListWidget:focus" in dark_qss
        assert "QListWidget::item:focus" in dark_qss
        assert f"border: 2px solid {Colors.FOCUS_RING_DARK}" in dark_qss
        assert contrast_ratio(Colors.FOCUS_RING_DARK, Colors.SURFACE_CARD_DARK) >= 3.0
        assert contrast_ratio(Colors.FOCUS_RING_DARK, "#202020") >= 3.0
    finally:
        widget.deleteLater()
        setTheme(Theme.LIGHT)
        QApplication.processEvents()


# ---------------------------------------------------------------------------
# 2. Backward compatibility & opt-in reorder toolbar
# ---------------------------------------------------------------------------


def test_reorder_toolbar_is_opt_in_by_default(qapp):
    """Default DragDropListWidget omits reorder toolbar and shortcuts for non-ordered pages."""
    widget = DragDropListWidget()
    try:
        assert widget.reorder_toolbar is None
        assert widget.up_action is None
        assert widget.down_action is None
        assert widget.remove_action is None
    finally:
        widget.deleteLater()


def test_reorder_toolbar_buttons_have_accessible_metadata_and_boundary_states(qtbot):
    """Toolbar buttons expose accessible names/descriptions/tooltips and track boundaries."""
    container = QWidget()
    layout = QVBoxLayout(container)
    widget = DragDropListWidget(container, enable_reorder=True)
    toolbar = widget.reorder_toolbar
    assert isinstance(toolbar, ListReorderToolbar)
    layout.addWidget(toolbar)
    layout.addWidget(widget)
    qtbot.addWidget(container)
    container.show()

    for btn in (toolbar.up_btn, toolbar.down_btn, toolbar.remove_btn):
        assert btn.accessibleName()
        assert btn.accessibleDescription()
        assert btn.toolTip()

    # Empty list: all buttons disabled
    assert not toolbar.up_btn.isEnabled()
    assert not toolbar.down_btn.isEnabled()
    assert not toolbar.remove_btn.isEnabled()

    widget.add_files(["/a/1.png", "/a/2.png", "/a/3.png"])
    # No selection yet: still disabled
    assert not toolbar.up_btn.isEnabled()
    assert not toolbar.down_btn.isEnabled()
    assert not toolbar.remove_btn.isEnabled()

    # Row 0 (top boundary): up disabled, down & remove enabled
    widget.setCurrentRow(0)
    assert not toolbar.up_btn.isEnabled()
    assert toolbar.down_btn.isEnabled()
    assert toolbar.remove_btn.isEnabled()

    # Row 1 (middle): all enabled
    widget.setCurrentRow(1)
    assert toolbar.up_btn.isEnabled()
    assert toolbar.down_btn.isEnabled()
    assert toolbar.remove_btn.isEnabled()

    # Row 2 (bottom boundary): up & remove enabled, down disabled
    widget.setCurrentRow(2)
    assert toolbar.up_btn.isEnabled()
    assert not toolbar.down_btn.isEnabled()
    assert toolbar.remove_btn.isEnabled()

    # Click Up button -> moves item 2 to row 1
    qtbot.mouseClick(toolbar.up_btn, Qt.MouseButton.LeftButton)
    assert widget.get_files() == ["/a/1.png", "/a/3.png", "/a/2.png"]
    assert widget.currentRow() == 1
    assert toolbar.up_btn.isEnabled()
    assert toolbar.down_btn.isEnabled()

    # Click Down button -> moves item 1 back to row 2
    qtbot.mouseClick(toolbar.down_btn, Qt.MouseButton.LeftButton)
    assert widget.get_files() == ["/a/1.png", "/a/2.png", "/a/3.png"]
    assert widget.currentRow() == 2
    assert not toolbar.down_btn.isEnabled()

    # Click Remove button -> removes row 2
    qtbot.mouseClick(toolbar.remove_btn, Qt.MouseButton.LeftButton)
    assert widget.get_files() == ["/a/1.png", "/a/2.png"]
    assert widget.currentRow() == 1
    assert toolbar.up_btn.isEnabled()
    assert not toolbar.down_btn.isEnabled()


# ---------------------------------------------------------------------------
# 3. Built-in methods, list_changed signal, focus preservation & scoped shortcuts
# ---------------------------------------------------------------------------


def test_methods_emit_list_changed_and_preserve_focus_and_selection(qtbot):
    widget = DragDropListWidget(enable_reorder=True)
    qtbot.addWidget(widget)
    widget.show()

    changes = []
    widget.list_changed.connect(lambda: changes.append(widget.get_files()))

    widget.add_files(["/a/1.png", "/a/2.png", "/a/3.png"])
    assert len(changes) == 1

    widget.setFocus()
    widget.setCurrentRow(0)
    # Moving up at row 0 is a no-op
    assert not widget.move_up()
    assert len(changes) == 1

    # Move down from row 0 -> row 1
    assert widget.move_down()
    assert widget.get_files() == ["/a/2.png", "/a/1.png", "/a/3.png"]
    assert widget.currentRow() == 1
    assert widget.item(1).isSelected()
    assert len(changes) == 2

    # Move up from row 1 -> row 0
    assert widget.move_up()
    assert widget.get_files() == ["/a/1.png", "/a/2.png", "/a/3.png"]
    assert widget.currentRow() == 0
    assert widget.item(0).isSelected()
    assert len(changes) == 3

    # Remove row 0 -> selects new row 0
    assert widget.remove_selected()
    assert widget.get_files() == ["/a/2.png", "/a/3.png"]
    assert widget.currentRow() == 0
    assert len(changes) == 4


def test_shortcuts_are_widget_scoped_and_do_not_conflict_with_line_edit(qtbot):
    """Ctrl+Up, Ctrl+Down, and Delete use WidgetWithChildrenShortcut and don't steal LineEdit Delete."""
    container = QWidget()
    layout = QVBoxLayout(container)
    line_edit = LineEdit(container)
    line_edit.setText("hello")
    widget = DragDropListWidget(container, enable_reorder=True)
    layout.addWidget(line_edit)
    layout.addWidget(widget)
    qtbot.addWidget(container)
    container.show()

    for action in (widget.up_action, widget.down_action, widget.remove_action):
        assert action is not None
        assert action.shortcutContext() == Qt.ShortcutContext.WidgetWithChildrenShortcut

    widget.add_files(["/a/1.png", "/a/2.png", "/a/3.png"])
    widget.setCurrentRow(2)

    # Trigger widget-scoped actions directly and verify reorder/remove
    widget.up_action.trigger()
    assert widget.get_files() == ["/a/1.png", "/a/3.png", "/a/2.png"]

    widget.down_action.trigger()
    assert widget.get_files() == ["/a/1.png", "/a/2.png", "/a/3.png"]

    # Pressing Delete while LineEdit has focus must edit text, not delete list items
    line_edit.setFocus()
    line_edit.setCursorPosition(0)
    QApplication.processEvents()
    qtbot.keyClick(line_edit, Qt.Key.Key_Delete)
    assert line_edit.text() == "ello"
    assert widget.get_files() == ["/a/1.png", "/a/2.png", "/a/3.png"]

    # Triggering remove_action on the list removes the selected row
    widget.remove_action.trigger()
    assert widget.get_files() == ["/a/1.png", "/a/2.png"]


# ---------------------------------------------------------------------------
# 4. Busy-state blocking
# ---------------------------------------------------------------------------


def test_disabled_list_blocks_reorder_shortcuts_and_drops(qtbot, tmp_path):
    """When DragDropListWidget is disabled, toolbar buttons, actions, methods, and drops are blocked."""
    container = QWidget()
    layout = QVBoxLayout(container)
    widget = DragDropListWidget(container, enable_reorder=True)
    toolbar = widget.reorder_toolbar
    layout.addWidget(toolbar)
    layout.addWidget(widget)
    qtbot.addWidget(container)
    container.show()

    f1 = tmp_path / "1.png"
    f2 = tmp_path / "2.png"
    f3 = tmp_path / "3.png"
    for f in (f1, f2, f3):
        f.write_bytes(b"img")

    widget.add_files([str(f1), str(f2), str(f3)])
    widget.setCurrentRow(1)
    assert toolbar.up_btn.isEnabled()
    assert toolbar.down_btn.isEnabled()
    assert toolbar.remove_btn.isEnabled()

    # Disable widget (simulating busy WorkerThread)
    widget.setEnabled(False)
    assert not toolbar.up_btn.isEnabled()
    assert not toolbar.down_btn.isEnabled()
    assert not toolbar.remove_btn.isEnabled()
    assert not widget.up_action.isEnabled()
    assert not widget.down_action.isEnabled()
    assert not widget.remove_action.isEnabled()

    assert not widget.move_up()
    assert not widget.move_down()
    assert not widget.remove_selected()
    assert widget.get_files() == [str(f1), str(f2), str(f3)]

    # Drag/drop events must be ignored while disabled
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(f1))])
    drop_event = MagicMock()
    drop_event.mimeData.return_value = mime
    drop_event.source.return_value = None
    widget.dragEnterEvent(drop_event)
    drop_event.ignore.assert_called_once()
    drop_event.ignore.reset_mock()
    widget.dropEvent(drop_event)
    drop_event.ignore.assert_called_once()

    # Re-enabling restores accurate boundary/selection button states
    widget.setEnabled(True)
    assert toolbar.up_btn.isEnabled()
    assert toolbar.down_btn.isEnabled()
    assert toolbar.remove_btn.isEnabled()
    assert widget.up_action.isEnabled()
    assert widget.down_action.isEnabled()
    assert widget.remove_action.isEnabled()


# ---------------------------------------------------------------------------
# 5. ImagePdfInterface integration & merged PDF page order consistency
# ---------------------------------------------------------------------------


def test_image_pdf_interface_reorder_and_export_order_matches_list(qtbot, monkeypatch, tmp_path):
    """Reordering images via buttons and shortcuts in ImagePdfInterface matches exported PDF page order."""
    from ui.interfaces.image import image_pdf_interface as mod

    # Create 3 distinct-width images so PDF page widths uniquely identify order
    img_a = tmp_path / "a.png"
    img_b = tmp_path / "b.png"
    img_c = tmp_path / "c.png"
    Image.new("RGB", (100, 100), color="red").save(img_a)
    Image.new("RGB", (200, 100), color="green").save(img_b)
    Image.new("RGB", (300, 100), color="blue").save(img_c)
    out_pdf = tmp_path / "merged.pdf"

    page = mod.ImagePdfInterface()
    qtbot.addWidget(page)
    page.show()

    assert page.reorder_toolbar is page.list_widget.reorder_toolbar
    assert page.up_btn is page.reorder_toolbar.up_btn
    assert page.down_btn is page.reorder_toolbar.down_btn
    assert page.remove_btn is page.reorder_toolbar.remove_btn
    assert not page.start_btn.isEnabled()

    page.on_files_dropped([str(img_a), str(img_b), str(img_c)])
    assert page.start_btn.isEnabled()
    assert page.list_widget.get_files() == [str(img_a), str(img_b), str(img_c)]

    # Move C (row 2) up twice via Up button -> [C, A, B]
    page.list_widget.setCurrentRow(2)
    qtbot.mouseClick(page.up_btn, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(page.up_btn, Qt.MouseButton.LeftButton)
    assert page.list_widget.get_files() == [str(img_c), str(img_a), str(img_b)]
    assert not page.up_btn.isEnabled()

    # Move C down once via shortcut action -> [A, C, B]
    page.list_widget.down_action.trigger()
    assert page.list_widget.get_files() == [str(img_a), str(img_c), str(img_b)]

    # Move B (row 2) up twice via shortcut action -> [B, A, C]
    page.list_widget.setCurrentRow(2)
    page.list_widget.up_action.trigger()
    page.list_widget.up_action.trigger()
    assert page.list_widget.get_files() == [str(img_b), str(img_a), str(img_c)]

    # Export merged PDF and verify page widths match [B (200), A (100), C (300)]
    import ui.widgets.notifications as notif_mod
    monkeypatch.setattr(mod.QFileDialog, "getSaveFileName", lambda *a, **k: (str(out_pdf), "PDF Files (*.pdf)"))
    monkeypatch.setattr(notif_mod.InfoBar, "success", lambda *a, **k: None)
    monkeypatch.setattr(notif_mod.InfoBar, "error", lambda *a, **k: None)

    page.start_conversion()
    qtbot.waitUntil(lambda: page.thread is None and page.start_btn.isEnabled(), timeout=10000)

    assert out_pdf.exists()
    reader = PdfReader(out_pdf)
    assert len(reader.pages) == 3
    widths = [round(float(p.mediabox.width)) for p in reader.pages]
    # B (200) > A (100) and C (300) > B (200)
    assert widths[1] < widths[0] < widths[2], f"Expected widths order [B, A, C], got {widths}"

    # Removing all items disables start_btn automatically via list_changed
    for _ in range(3):
        page.list_widget.setCurrentRow(0)
        qtbot.mouseClick(page.remove_btn, Qt.MouseButton.LeftButton)
    assert page.list_widget.count() == 0
    assert not page.start_btn.isEnabled()


def test_image_pdf_interface_disables_reorder_controls_while_busy(qtbot, monkeypatch, tmp_path):
    """During active conversion in ImagePdfInterface, list and reorder toolbar are disabled."""
    from ui.interfaces.image import image_pdf_interface as mod

    img_a = tmp_path / "a.png"
    img_b = tmp_path / "b.png"
    Image.new("RGB", (50, 50), color="red").save(img_a)
    Image.new("RGB", (60, 50), color="blue").save(img_b)
    out_pdf = tmp_path / "out.pdf"

    entered, release = Event(), Event()
    orig_convert = mod.ImageToPdfConverter.convert

    def delayed_convert(self_conv, image_paths, output_path, merge=True, *, on_log=None, on_finished=None):
        entered.set()
        release.wait(10)
        return orig_convert(self_conv, image_paths, output_path, merge, on_log=on_log, on_finished=on_finished)

    import ui.widgets.notifications as notif_mod
    monkeypatch.setattr(mod.ImageToPdfConverter, "convert", delayed_convert)
    monkeypatch.setattr(mod.QFileDialog, "getSaveFileName", lambda *a, **k: (str(out_pdf), "PDF Files (*.pdf)"))
    monkeypatch.setattr(notif_mod.InfoBar, "success", lambda *a, **k: None)
    monkeypatch.setattr(notif_mod.InfoBar, "error", lambda *a, **k: None)

    page = mod.ImagePdfInterface()
    qtbot.addWidget(page)
    page.show()
    page.on_files_dropped([str(img_a), str(img_b)])
    page.list_widget.setCurrentRow(1)
    assert page.up_btn.isEnabled()
    assert page.remove_btn.isEnabled()

    try:
        page.start_conversion()
        qtbot.waitUntil(entered.is_set, timeout=5000)

        assert not page.list_widget.isEnabled()
        assert not page.up_btn.isEnabled()
        assert not page.down_btn.isEnabled()
        assert not page.remove_btn.isEnabled()
        assert not page.list_widget.move_up()
        assert page.list_widget.get_files() == [str(img_a), str(img_b)]

        release.set()
        qtbot.waitUntil(lambda: page.thread is None and page.list_widget.isEnabled(), timeout=10000)
        assert page.up_btn.isEnabled()
        assert not page.down_btn.isEnabled()
        assert page.remove_btn.isEnabled()
    finally:
        release.set()
        if page.thread is not None:
            page.thread.wait(2000)


# ---------------------------------------------------------------------------
# 6. PDFMergeInterface shared toolbar & busy-state blocking
# ---------------------------------------------------------------------------


def test_pdf_merge_interface_uses_shared_reorder_toolbar_and_blocks_during_merge(qtbot, monkeypatch, tmp_path):
    """PDFMergeInterface adopts DragDropListWidget's toolbar/shortcuts and disables them while merging."""
    from core import task_registry
    from core.features.pdf import pdf_merger as merger_mod
    from ui.interfaces.pdf.pdf_merge_interface import PDFMergeInterface

    registry = task_registry.TaskRegistry()
    monkeypatch.setattr(task_registry, "registry", registry)

    pdf_a = tmp_path / "a.pdf"
    pdf_b = tmp_path / "b.pdf"
    for p in (pdf_a, pdf_b):
        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        writer.write(p)
    out_pdf = tmp_path / "merged.pdf"

    entered, release = Event(), Event()

    def delayed_reader(*args, **kwargs):
        reader = PdfReader(*args, **kwargs)
        entered.set()
        release.wait(10)
        return reader

    monkeypatch.setattr(merger_mod, "PdfReader", delayed_reader)

    page = PDFMergeInterface()
    qtbot.addWidget(page)
    page.show()

    # Uses shared toolbar and has no duplicated page-level reorder actions
    assert page.reorder_toolbar is page.list_widget.reorder_toolbar
    assert page.up_btn is page.list_widget.reorder_toolbar.up_btn
    assert page.down_btn is page.list_widget.reorder_toolbar.down_btn
    assert page.remove_btn is page.list_widget.reorder_toolbar.remove_btn
    assert not hasattr(page, "del_action")
    assert not hasattr(page, "up_action")
    assert not hasattr(page, "down_action")

    page.on_files_dropped([str(pdf_a), str(pdf_b)])
    page.out_edit.setText(str(out_pdf))
    page.list_widget.setCurrentRow(1)
    assert page.up_btn.isEnabled()
    assert not page.down_btn.isEnabled()
    assert page.remove_btn.isEnabled()

    # Pressing Delete in out_edit does NOT remove items from list_widget
    page.out_edit.setFocus()
    page.out_edit.setCursorPosition(0)
    qtbot.keyClick(page.out_edit, Qt.Key.Key_Delete)
    assert page.list_widget.count() == 2
    page.out_edit.setText(str(out_pdf))

    try:
        page.start_merge()
        qtbot.waitUntil(entered.is_set, timeout=5000)

        assert not page.list_widget.isEnabled()
        assert not page.up_btn.isEnabled()
        assert not page.down_btn.isEnabled()
        assert not page.remove_btn.isEnabled()
        assert not page.list_widget.up_action.isEnabled()
        assert not page.list_widget.move_up()
        assert [Path(p) for p in page._get_all_paths()] == [pdf_a, pdf_b]

        release.set()
        qtbot.waitUntil(lambda: page.start_btn.isEnabled(), timeout=10000)

        assert page.list_widget.isEnabled()
        assert page.up_btn.isEnabled()
        assert not page.down_btn.isEnabled()
        assert page.remove_btn.isEnabled()
    finally:
        release.set()
        if page.thread is not None:
            page.thread.wait(2000)
        qtbot.waitUntil(lambda: not registry.has_active())
        registry.deleteLater()
