"""Tests for set-backed O(1) path tracking in DragDropListWidget and feature interfaces."""

import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PyQt6.QtCore import QMimeData, Qt
from PyQt6.QtWidgets import QListWidgetItem

from ui.widgets.drag_drop_list import DragDropListWidget


PROJECT_ROOT = Path(__file__).resolve().parent.parent

LIST_BASED_INTERFACE_FILES = [
    "ui/interfaces/pdf/pdf_compress_interface.py",
    "ui/interfaces/pdf/pdf_render_interface.py",
    "ui/interfaces/pdf/pdf_image_extract_interface.py",
    "ui/interfaces/image/image_vector_interface.py",
    "ui/interfaces/image/image_pdf_interface.py",
    "ui/interfaces/image/watermark_remove_interface.py",
    "ui/interfaces/text/markdown_pdf_batch_interface.py",
    "ui/interfaces/text/txt_pdf_interface.py",
    "ui/interfaces/office/libreoffice_batch_interface.py",
    "ui/interfaces/office/doc_to_docx_interface.py",
    "ui/interfaces/office/ppt_image_interface.py",
    "ui/interfaces/office/office_convert_interface.py",
    "ui/interfaces/pdf/pdf_merge_interface.py",
    "ui/interfaces/image/image_convert_interface.py",
]


class TestDragDropListWidgetPathTracking:
    def test_add_files_does_not_call_find_items(self, qapp, monkeypatch):
        widget = DragDropListWidget()
        monkeypatch.setattr(
            widget,
            "findItems",
            lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("findItems must not be called")),
        )

        added = widget.add_files(["/dir_a/doc.pdf", "/dir_b/doc.pdf", "/dir_a/doc.pdf"])
        assert added == 2
        assert widget.count() == 2
        assert widget.get_files() == ["/dir_a/doc.pdf", "/dir_b/doc.pdf"]
        widget.deleteLater()

    def test_dedup_by_full_path_allows_same_basename_in_different_folders(self, qapp):
        widget = DragDropListWidget()
        p1 = "/folder1/report.pdf"
        p2 = "/folder2/report.pdf"

        assert widget.add_files([p1, p2]) == 2
        assert widget.add_files([p1]) == 0
        assert widget.get_files() == [p1, p2]
        assert widget.item(0).text() == "report.pdf"
        assert widget.item(1).text() == "report.pdf"
        widget.deleteLater()

    def test_extension_filtering_and_return_count(self, qapp):
        widget = DragDropListWidget()
        paths = ["/a/1.PDF", "/a/2.txt", "/a/3.pdf", "/a/3.pdf", "/a/4.doc"]

        added = widget.add_files(paths, extensions=(".pdf",))
        assert added == 2
        assert widget.get_files() == ["/a/1.PDF", "/a/3.pdf"]

        # Extensions without leading dot are also normalized
        added2 = widget.add_files(["/a/5.doc", "/a/6.DOC"], extensions=("doc",))
        assert added2 == 2
        assert widget.count() == 4
        widget.deleteLater()

    def test_check_exists_and_existing_only(self, qapp, tmp_path):
        existing = tmp_path / "exists.md"
        existing.write_text("# hi", encoding="utf-8")
        missing = tmp_path / "missing.md"

        widget = DragDropListWidget()
        added = widget.add_files([str(existing), str(missing)], check_exists=True)
        assert added == 1
        assert widget.get_files(existing_only=True) == [str(existing)]

        existing.unlink()
        assert widget.get_files(existing_only=False) == [str(existing)]
        assert widget.get_files(existing_only=True) == []
        widget.deleteLater()

    def test_take_item_and_clear_allow_re_adding(self, qapp):
        widget = DragDropListWidget()
        p1, p2, p3 = "/a/1.pdf", "/a/2.pdf", "/a/3.pdf"
        assert widget.add_files([p1, p2, p3]) == 3

        taken = widget.takeItem(1)
        assert taken is not None
        assert not widget.has_file(p2)
        assert widget.get_files() == [p1, p3]

        # Re-adding removed item succeeds
        assert widget.add_files([p2]) == 1
        assert widget.has_file(p2)
        assert widget.get_files() == [p1, p3, p2]

        # Clearing removes all paths so re-adding succeeds
        widget.clear()
        assert widget.count() == 0
        assert not widget.has_file(p1)
        assert widget.add_files([p1, p2]) == 2
        assert widget.get_files() == [p1, p2]
        widget.deleteLater()

    def test_reorder_with_take_and_insert_preserves_order_and_set(self, qapp):
        widget = DragDropListWidget()
        p1, p2, p3 = "/a/1.pdf", "/a/2.pdf", "/a/3.pdf"
        widget.add_files([p1, p2, p3])

        # Simulate move_up on row 2
        item = widget.takeItem(2)
        widget.insertItem(1, item)

        assert widget.get_files() == [p1, p3, p2]
        assert widget.has_file(p3)
        # Re-adding moved item must still be treated as duplicate
        assert widget.add_files([p3]) == 0
        widget.deleteLater()

    def test_internal_drop_event_syncs_paths(self, qapp, monkeypatch):
        widget = DragDropListWidget()
        p1, p2 = "/a/1.pdf", "/a/2.pdf"
        widget.add_files([p1, p2])

        # Simulate Qt internal drop reordering items in the model
        def fake_super_drop(self_widget, event):
            # Swap items directly via QListWidget C++ base to mimic internal move
            item = super(DragDropListWidget, self_widget).takeItem(1)
            super(DragDropListWidget, self_widget).insertItem(0, item)

        from PyQt6.QtWidgets import QListWidget
        monkeypatch.setattr(QListWidget, "dropEvent", fake_super_drop)

        event = MagicMock()
        mime = QMimeData()
        event.mimeData.return_value = mime
        event.source.return_value = widget

        widget.dropEvent(event)
        assert widget.get_files() == [p2, p1]
        assert widget.has_file(p1)
        assert widget.has_file(p2)
        assert widget.add_files([p1, p2]) == 0
        widget.deleteLater()


class TestInterfaceDelegation:
    def test_pdf_merge_reorder_remove_and_readd(self, qapp):
        from ui.interfaces.pdf.pdf_merge_interface import PDFMergeInterface

        page = PDFMergeInterface()
        p1, p2, p3 = "/tmp/a.pdf", "/tmp/b.pdf", "/tmp/c.pdf"
        page.on_files_dropped([p1, p2, p3, "/tmp/ignored.txt", p1])
        assert page._get_all_paths() == [p1, p2, p3]

        page.list_widget.setCurrentRow(2)
        page.move_up()
        assert page._get_all_paths() == [p1, p3, p2]
        assert page.list_widget.add_files([p3]) == 0

        page.list_widget.setCurrentRow(0)
        page.move_down()
        assert page._get_all_paths() == [p3, p1, p2]

        page.list_widget.setCurrentRow(1)
        page.list_widget.item(1).setSelected(True)
        page.remove_selected()
        assert page._get_all_paths() == [p3, p2]

        # Re-add removed file
        page.on_files_dropped([p1])
        assert page._get_all_paths() == [p3, p2, p1]
        page.deleteLater()

    def test_image_convert_remove_and_readd(self, qapp):
        from ui.interfaces.image.image_convert_interface import ImageConvertInterface

        page = ImageConvertInterface()
        p1, p2 = "/tmp/1.png", "/tmp/2.jpg"
        page.on_files_dropped([p1, p2, p1])
        assert page._get_all_paths() == [p1, p2]
        assert page.start_btn.isEnabled()

        page.list_widget.item(0).setSelected(True)
        page.remove_selection()
        assert page._get_all_paths() == [p2]

        page.on_files_dropped([p1])
        assert page._get_all_paths() == [p2, p1]

        page.clear_files()
        assert page._get_all_paths() == []
        assert not page.start_btn.isEnabled()
        page.deleteLater()

    def test_image_vector_remove_readd_and_files_property(self, qapp):
        from ui.interfaces.image.image_vector_interface import ImageVectorInterface

        page = ImageVectorInterface()
        p1, p2 = "/tmp/logo1.png", "/tmp/logo2.png"
        page.on_files_dropped([p1, p2, p1])
        assert page.files == [p1, p2]

        page.list_widget.item(0).setSelected(True)
        page.remove_selection()
        assert page.files == [p2]

        page.on_files_dropped([p1])
        assert page.files == [p2, p1]

        # Direct assignment via property stays synchronized
        page.files = [p1]
        assert page.list_widget.get_files() == [p1]
        assert page.list_widget.has_file(p1)
        assert not page.list_widget.has_file(p2)
        page.deleteLater()

    def test_pdf_image_extract_and_txt_pdf_delegation(self, qapp):
        from ui.interfaces.pdf.pdf_image_extract_interface import PDFImageExtractInterface
        from ui.interfaces.text.txt_pdf_interface import TxtPdfInterface

        pdf_page = PDFImageExtractInterface()
        pdf_page.on_files_dropped(["/d/a.pdf", "/d/b.txt", "/d/a.pdf"])
        assert pdf_page.list_widget.get_files() == ["/d/a.pdf"]
        assert pdf_page.out_edit.text() == "/d"
        pdf_page.clear_files()
        assert pdf_page.list_widget.count() == 0
        pdf_page.deleteLater()

        txt_page = TxtPdfInterface()
        txt_page.on_files_dropped(["/d/a.txt", "/d/b.txt", "/d/a.txt"])
        assert txt_page.list_widget.get_files() == ["/d/a.txt", "/d/b.txt"]
        assert txt_page.out_edit.text() == "/d"
        txt_page.clear_files()
        assert txt_page.list_widget.count() == 0
        txt_page.deleteLater()

    def test_batch_rename_interface_set_backed_dedup(self, qapp, tmp_path):
        from ui.interfaces.utils.batch_rename_interface import BatchRenameInterface

        f1 = tmp_path / "a.txt"
        f2 = tmp_path / "b.txt"
        f1.write_text("1", encoding="utf-8")
        f2.write_text("2", encoding="utf-8")
        missing = tmp_path / "missing.txt"

        page = BatchRenameInterface()
        page.on_files_added([str(f1), str(f2), str(f1), str(missing)])
        assert page.files == [str(f1), str(f2)]
        assert page._file_set == {str(f1), str(f2)}
        assert page.preview_btn.isEnabled()

        # Re-adding duplicates is a no-op
        page.on_files_added([str(f1), str(f2)])
        assert page.files == [str(f1), str(f2)]

        # Clearing resets both list and set so re-adding works
        page.clear_files()
        assert page.files == []
        assert page._file_set == set()
        assert not page.preview_btn.isEnabled()

        page.on_files_added([str(f2)])
        assert page.files == [str(f2)]
        assert page._file_set == {str(f2)}
        page.deleteLater()


class TestNoLinearScanRegressions:
    def test_interfaces_have_no_linear_membership_loops(self):
        for rel_path in LIST_BASED_INTERFACE_FILES:
            source = (PROJECT_ROOT / rel_path).read_text(encoding="utf-8")
            assert "not in self.files" not in source, f"Linear scan found in {rel_path}"
            assert "not in current_paths" not in source, f"Linear scan found in {rel_path}"

    def test_drag_drop_list_does_not_use_find_items(self):
        source = (PROJECT_ROOT / "ui/widgets/drag_drop_list.py").read_text(encoding="utf-8")
        assert "findItems(" not in source

    def test_benchmark_10000_path_deduplication_under_10ms(self, qapp, monkeypatch):
        """Deduplicating 10,000 paths must complete in well under 10 ms."""
        paths = [f"/batch/dir_{i % 100}/file_{i}.pdf" for i in range(10_000)]

        # 1. DragDropListWidget: pre-populated with 10,000 paths, re-adding 10,000 duplicates
        widget = DragDropListWidget()
        widget._paths.update(paths)

        t0 = time.perf_counter()
        added = widget.add_files(paths, extensions=(".pdf",))
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert added == 0
        assert elapsed_ms < 10.0, f"DragDropListWidget 10k dedup took {elapsed_ms:.2f} ms (>= 10 ms)"
        widget.deleteLater()

        # 2. BatchRenameInterface: 10,000 unique paths with os.path.isfile stubbed
        from ui.interfaces.utils import batch_rename_interface as br_mod

        page = br_mod.BatchRenameInterface()
        monkeypatch.setattr(br_mod.os.path, "isfile", lambda p: True)
        monkeypatch.setattr(page, "update_file_list", lambda: None)
        import ui.widgets.notifications as notif_mod
        monkeypatch.setattr(notif_mod.InfoBar, "success", lambda *a, **k: None)

        t0 = time.perf_counter()
        page.on_files_added(paths)
        elapsed_br_ms = (time.perf_counter() - t0) * 1000.0
        assert len(page.files) == 10_000
        assert len(page._file_set) == 10_000
        assert elapsed_br_ms < 10.0, f"BatchRenameInterface 10k dedup took {elapsed_br_ms:.2f} ms (>= 10 ms)"
        page.deleteLater()
