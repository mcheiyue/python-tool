import os
from pathlib import Path
import pytest
from pypdf import PdfReader, PdfWriter

from core.features.pdf.pdf_merger import PDFMerger
from core.features.pdf.pdf_splitter import PDFSplitter
from core.features.pdf.pdf_image_extractor import (
    PDFImageExtractor,
    _resolve_contained_image_path,
    _sanitize_image_name,
)


def _make_pdf(path, pages):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    with open(path, "wb") as f:
        writer.write(f)


def _make_pdf_with_xobject_image(path: Path, xobject_key: bytes) -> None:
    """构造包含指定原始 XObject NameObject 键的最小 1x1 RGB PDF。"""
    img_data = b"\xff\x00\x00"
    content = b"q 10 0 0 10 0 0 cm " + xobject_key + b" Do Q"
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 10 10] "
            b"/Resources << /XObject << " + xobject_key + b" 4 0 R >> >> "
            b"/Contents 5 0 R >>\nendobj\n"
        ),
        (
            b"4 0 obj\n<< /Type /XObject /Subtype /Image /Width 1 /Height 1 "
            b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Length "
            + str(len(img_data)).encode("ascii")
            + b" >>\nstream\n"
            + img_data
            + b"\nendstream\nendobj\n"
        ),
        (
            b"5 0 obj\n<< /Length "
            + str(len(content)).encode("ascii")
            + b" >>\nstream\n"
            + content
            + b"\nendstream\nendobj\n"
        ),
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)

    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    path.write_bytes(bytes(pdf))


class TestPDFMergerCharacterization:
    def test_merge_two_files(self, tmp_path):
        f1 = tmp_path / "a.pdf"
        _make_pdf(str(f1), 3)
        f2 = tmp_path / "b.pdf"
        _make_pdf(str(f2), 2)
        out = tmp_path / "merged.pdf"

        events = []
        merger = PDFMerger()
        merger.merge(
            [str(f1), str(f2)], str(out),
            on_finished=lambda ok, msg: events.append((ok, msg)),
        )

        assert events == [(True, "成功合并 2 个文件")]
        assert len(PdfReader(str(out)).pages) == 5

    def test_merge_empty_list(self, tmp_path):
        events = []
        merger = PDFMerger()
        merger.merge(
            [], str(tmp_path / "out.pdf"),
            on_finished=lambda ok, msg: events.append((ok, msg)),
        )

        assert events == [(False, "文件列表为空")]
        assert not (tmp_path / "out.pdf").exists()

    def test_merge_aborts_on_unreadable(self, tmp_path):
        good = tmp_path / "ok.pdf"
        _make_pdf(str(good), 1)
        bad = tmp_path / "bad.pdf"
        bad.write_text("not a pdf")
        out = tmp_path / "out.pdf"

        events = []
        merger = PDFMerger()
        merger.merge(
            [str(good), str(bad)], str(out),
            on_finished=lambda ok, msg: events.append((ok, msg)),
        )

        assert len(events) == 1
        ok, msg = events[0]
        assert ok is False
        assert "读取文件" in msg and "失败" in msg
        assert not out.exists()


class TestPDFSplitterCharacterization:
    def test_split_ranges(self, tmp_path):
        src = tmp_path / "doc.pdf"
        _make_pdf(str(src), 5)

        events = []
        splitter = PDFSplitter()
        splitter.split(
            str(src), "1-2, 4", str(tmp_path),
            on_finished=lambda ok, msg: events.append((ok, msg)),
        )

        assert events[0][0] is True
        assert "拆分完成" in events[0][1]
        parts = list(tmp_path.glob("doc_part*"))
        assert sorted(p.name for p in parts) == ["doc_part1_1-2.pdf", "doc_part2_4-4.pdf"]
        counts = {p.name: len(PdfReader(str(p)).pages) for p in parts}
        assert counts["doc_part1_1-2.pdf"] == 2
        assert counts["doc_part2_4-4.pdf"] == 1

    def test_split_invalid_range_text(self, tmp_path):
        src = tmp_path / "doc.pdf"
        _make_pdf(str(src), 3)

        events = []
        splitter = PDFSplitter()
        splitter.split(
            str(src), "abc", str(tmp_path),
            on_finished=lambda ok, msg: events.append((ok, msg)),
        )

        assert events == [(False, "无效的页码范围")]

    def test_split_out_of_range_produces_nothing_and_fails(self, tmp_path):
        src = tmp_path / "doc.pdf"
        _make_pdf(str(src), 1)

        events = []
        PDFSplitter().split(
            str(src), "99", str(tmp_path),
            on_finished=lambda ok, msg: events.append((ok, msg)),
        )

        assert events[0][0] is False, f"零产出不能算成功：{events}"
        assert not list(tmp_path.glob("doc_part*"))

    def test_parse_ranges_variants(self):
        splitter = PDFSplitter()
        assert splitter._parse_ranges("1-5, 8, 10-end", 12) == [(1, 5), (8, 8), (10, 12)]
        assert splitter._parse_ranges("1-2，4", 5) == [(1, 2), (4, 4)]
        assert splitter._parse_ranges("3", 5) == [(3, 3)]
        assert splitter._parse_ranges("5-3", 5) == [(3, 5)]
        assert splitter._parse_ranges("0-2", 5) == [(1, 2)]
        assert splitter._parse_ranges("abc", 5) is None


class TestPDFImageExtractorCharacterization:
    def test_extract_empty_list(self, tmp_path):
        events = []
        extractor = PDFImageExtractor()
        extractor.extract([], str(tmp_path), on_finished=lambda a, b: events.append((a, b)))

        assert events == [(0, 0)]

    def test_extract_skips_non_pdf(self, tmp_path):
        txt = tmp_path / "note.txt"
        txt.write_text("hello")

        events = []
        extractor = PDFImageExtractor()
        extractor.extract([str(txt)], str(tmp_path), on_finished=lambda a, b: events.append((a, b)))

        assert events == [(0, 1)]

    def test_extract_blank_pdf_success_and_cleanup(self, tmp_path):
        src = tmp_path / "plain.pdf"
        _make_pdf(str(src), 2)

        events = []
        extractor = PDFImageExtractor()
        extractor.extract([str(src)], str(tmp_path), on_finished=lambda a, b: events.append((a, b)))

        assert events == [(1, 0)]
        assert not (tmp_path / "plain_images").exists()

    @pytest.mark.parametrize(
        "xobject_key",
        [
            b"/#2f..#2f..#2f..#2fcanary_marker",
            b"/#5c..#5c..#5ccanary_marker",
        ],
        ids=["posix_hex_traversal", "windows_backslash_traversal"],
    )
    def test_extract_blocks_path_traversal_xobject_names(self, tmp_path, xobject_key):
        out_dir = tmp_path / "nested" / "out"
        out_dir.mkdir(parents=True)
        src = tmp_path / "sample.pdf"
        _make_pdf_with_xobject_image(src, xobject_key)

        logs = []
        result = PDFImageExtractor().extract([str(src)], str(out_dir), on_log=logs.append)

        assert result.status.value == "success"
        assert result.succeeded == 1
        assert result.failed == 0

        images_dir = out_dir / "sample_images"
        assert images_dir.is_dir()
        extracted = list(images_dir.iterdir())
        assert len(extracted) == 1
        assert extracted[0].name.startswith("page1_img1_canary_marker")
        assert extracted[0].resolve().parent == images_dir.resolve()

        # 确保未向任何外部父目录写入 canary_marker 文件
        for parent in (out_dir, tmp_path / "nested", tmp_path):
            assert not list(parent.glob("canary_marker*"))
            assert not list(parent.glob("page1_img1_*"))
        assert not any("提取警告" in msg for msg in logs)

    def test_extract_normal_xobject_name_preserves_naming(self, tmp_path):
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        src = tmp_path / "normal.pdf"
        _make_pdf_with_xobject_image(src, b"/Im0")

        result = PDFImageExtractor().extract([str(src)], str(out_dir))

        assert result.status.value == "success"
        images_dir = out_dir / "normal_images"
        extracted = list(images_dir.iterdir())
        assert len(extracted) == 1
        assert extracted[0].name == "page1_img1_Im0.png"

    @pytest.mark.parametrize(
        ("raw_name", "expected"),
        [
            ("Im0.png", "Im0.png"),
            ("Image1.jpg", "Image1.jpg"),
            ("/../../../canary_marker.png", "canary_marker.png"),
            (r"\..\..\canary_marker.png", "canary_marker.png"),
            (r"C:\Windows\System32\evil.png", "evil.png"),
            ("bad:name*?.png", "bad_name__.png"),
            ("", "image.bin"),
            (None, "image.bin"),
            ("   ", "image.bin"),
            (".", "image.bin"),
            ("..", "image.bin"),
            ("...", "image.bin"),
            ("../../../..", "image.bin"),
            (".png", "image.png"),
            ("..png", "image.png"),
            ("  .jpg  ", "image.jpg"),
            (".bad_ext!", "image.bin"),
            ("foo/bar/", "image.bin"),
        ],
    )
    def test_sanitize_image_name_boundaries(self, raw_name, expected):
        assert _sanitize_image_name(raw_name) == expected

    def test_resolve_contained_image_path_rejects_escape(self, tmp_path):
        out_dir = tmp_path / "sample_images"
        out_dir.mkdir()

        with pytest.raises(ValueError):
            _resolve_contained_image_path(out_dir, "../escape.png")
        with pytest.raises(ValueError):
            _resolve_contained_image_path(out_dir, "sub/escape.png")

