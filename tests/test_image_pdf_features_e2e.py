"""Image + Pdf 家族功能级 E2E（真实输入 → 跑一遍 → 断言产出物）。

清单：.omo/feature-e2e-plan.md 批 3。本批四个模块此前零测试覆盖
（pdf_page_renderer 只有单页 smoke）。

本机实测：pypdf / PIL / PyMuPDF 全可用；Ghostscript 未装
→ use_ghostscript=True 应静默回退 PyMuPDF 而非报错。
"""
import io
import re

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter

from core.engines.pdf.ghostscript import GhostscriptCompressor
from core.features.image.color_extractor import ColorExtractor
from core.features.image.image_converter import ImageConverter
from core.features.pdf.image_to_pdf_converter import ImageToPdfConverter
from core.features.pdf.pdf_page_renderer import PDFPageRenderer


def _make_png(path, color):
    Image.new("RGB", (8, 8), color).save(path)
    return str(path)


def _make_pdf(path, pages):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    with open(path, "wb") as f:
        writer.write(f)
    return str(path)


# ---------- 10. ImageConverter：单文件格式转换 ----------


def test_image_converter_png_to_jpg(tmp_path):
    src = _make_png(tmp_path / "a.png", (255, 0, 0))
    out = tmp_path / "a.jpg"

    events = []
    ImageConverter().convert(
        src, str(out), "JPG", on_finished=lambda ok, msg: events.append((ok, msg))
    )

    assert events[0][0] is True, f"转换失败：{events}"
    assert events[0][1] == str(out), "成功时 msg 应为产出路径"
    assert Image.open(out).format == "JPEG", "实际格式与请求不符"


def test_image_converter_reports_missing_input(tmp_path):
    out = tmp_path / "nope.jpg"
    events = []
    ImageConverter().convert(
        str(tmp_path / "missing.png"),
        str(out),
        "JPG",
        on_finished=lambda ok, msg: events.append((ok, msg)),
    )

    assert events[0][0] is False, f"缺输入应报失败：{events}"
    assert not out.exists(), "失败时不应产出文件"


def _make_transparent_png(path, mode):
    """生成左半透明黑、右半不透明彩/灰色的 16x16 PNG，用于验证白底合成。"""
    if mode == "RGBA":
        img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        for x in range(8, 16):
            for y in range(16):
                img.putpixel((x, y), (20, 180, 40, 255))
        img.save(path, format="PNG")
        return str(path), (20, 180, 40)

    if mode == "LA":
        img = Image.new("LA", (16, 16), (0, 0))
        for x in range(8, 16):
            for y in range(16):
                img.putpixel((x, y), (100, 255))
        img.save(path, format="PNG")
        return str(path), (100, 100, 100)

    if mode == "P_TRANSPARENT":
        img = Image.new("P", (16, 16), 0)
        palette = [0, 0, 0, 20, 180, 40] + [0] * (256 * 3 - 6)
        img.putpalette(palette)
        for x in range(8, 16):
            for y in range(16):
                img.putpixel((x, y), 1)
        img.save(path, format="PNG", transparency=0)
        return str(path), (20, 180, 40)

    raise ValueError(f"Unsupported mode: {mode}")


def test_image_converter_can_replace_the_input_path(tmp_path):
    source = tmp_path / "image.png"
    _make_png(source, (30, 120, 210))

    result = ImageConverter().convert(str(source), str(source), "PNG")

    assert result.ok
    with Image.open(source) as converted:
        assert converted.format == "PNG"
        assert converted.getpixel((0, 0)) == (30, 120, 210)


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P_TRANSPARENT"])
@pytest.mark.parametrize("output_format", ["BMP", "JPG"])
def test_image_converter_composites_alpha_onto_white_without_split(
    tmp_path, monkeypatch, mode, output_format
):
    """回归测试：RGBA/LA/透明调色板转 BMP/JPG 时白底合成，且不调用 img.split()。"""
    src, expected_opaque = _make_transparent_png(tmp_path / f"{mode.lower()}.png", mode)
    ext = output_format.lower()
    out = tmp_path / f"{mode.lower()}.{ext}"

    def forbid_split(self):
        raise AssertionError("ImageConverter.convert 不应调用 Image.split()")

    monkeypatch.setattr(Image.Image, "split", forbid_split)

    result = ImageConverter().convert(src, str(out), output_format)
    assert result.ok, f"转换失败：{result.message}"

    with Image.open(out) as converted:
        assert converted.mode == "RGB"
        transparent_px = converted.getpixel((2, 8))
        opaque_px = converted.getpixel((12, 8))
        if output_format == "BMP":
            assert transparent_px == (255, 255, 255), f"{mode}->BMP 透明黑应合成为纯白，实得：{transparent_px}"
            assert opaque_px == expected_opaque, f"{mode}->BMP 不透明区域颜色异常：{opaque_px}"
        else:
            assert all(c >= 250 for c in transparent_px), f"{mode}->JPG 透明黑应合成为白色，实得：{transparent_px}"
            assert all(abs(a - b) <= 10 for a, b in zip(opaque_px, expected_opaque)), (
                f"{mode}->JPG 不透明区域颜色异常：实得 {opaque_px}，期望接近 {expected_opaque}"
            )


# ---------- 11. ImageToPdfConverter：合并模式页数 = 图片数 ----------


def test_image_to_pdf_merge_page_count(tmp_path):
    paths = [
        _make_png(tmp_path / "a.png", (255, 0, 0)),
        _make_png(tmp_path / "b.png", (0, 255, 0)),
        _make_png(tmp_path / "c.jpg", (0, 0, 255)),
    ]
    out = tmp_path / "merged.pdf"

    events = []
    ImageToPdfConverter().convert(
        paths, str(out), True, on_finished=lambda ok, msg: events.append((ok, msg))
    )

    assert events[0][0] is True, f"转换失败：{events}"
    assert events[0][1] == str(out), "成功时 msg 应为产出路径"
    assert len(PdfReader(str(out)).pages) == 3, "PDF 页数必须等于图片数"
    assert out.read_bytes()[:4] == b"%PDF", "魔数应为 %PDF"


def test_image_to_pdf_empty_input_reports_failure(tmp_path):
    events = []
    ImageToPdfConverter().convert(
        [], str(tmp_path / "x.pdf"), on_finished=lambda ok, msg: events.append((ok, msg))
    )

    assert events == [(False, "没有输入文件")], f"空输入载荷异常：{events}"
    assert not (tmp_path / "x.pdf").exists()


def test_image_to_pdf_single_mode_one_file_per_image(tmp_path):
    paths = [
        _make_png(tmp_path / "one.png", (1, 2, 3)),
        _make_png(tmp_path / "two.png", (4, 5, 6)),
    ]
    out_dir = tmp_path / "single"

    events = []
    ImageToPdfConverter().convert(
        paths, str(out_dir), False, on_finished=lambda ok, msg: events.append((ok, msg))
    )

    assert events[0][0] is True, f"单图模式失败：{events}"
    assert (out_dir / "one.pdf").exists() and (out_dir / "two.pdf").exists(), (
        "单图模式应每图一个 PDF"
    )
    assert "成功转换 2 个文件" in events[0][1], f"计数消息：{events[0][1]}"


@pytest.mark.parametrize("merge", [True, False])
@pytest.mark.parametrize("mode", ["RGBA", "LA", "P_TRANSPARENT"])
def test_image_to_pdf_composites_alpha_onto_white_without_split(
    tmp_path, monkeypatch, merge, mode
):
    """回归测试：RGBA/LA/透明调色板导出 PDF（合并/单图）时白底合成，且不调用 img.split()。"""
    src, expected_opaque = _make_transparent_png(tmp_path / f"{mode.lower()}.png", mode)
    out_target = tmp_path / "merged.pdf" if merge else tmp_path / "single_out"

    def forbid_split(self):
        raise AssertionError("ImageToPdfConverter 不应调用 Image.split()")

    monkeypatch.setattr(Image.Image, "split", forbid_split)

    events = []
    ImageToPdfConverter().convert(
        [src], str(out_target), merge=merge, on_finished=lambda ok, msg: events.append((ok, msg))
    )

    assert events and events[0][0] is True, f"转换失败：{events}"
    pdf_path = out_target if merge else out_target / f"{mode.lower()}.pdf"
    assert pdf_path.exists(), f"未生成 PDF：{pdf_path}"

    reader = PdfReader(str(pdf_path))
    assert len(reader.pages) == 1
    embedded_images = list(reader.pages[0].images)
    assert embedded_images, "PDF 页面应包含嵌入图像"
    embedded = embedded_images[0].image.convert("RGB")
    transparent_px = embedded.getpixel((2, 8))
    opaque_px = embedded.getpixel((12, 8))
    assert transparent_px == (255, 255, 255) or all(c >= 250 for c in transparent_px), (
        f"merge={merge} {mode}->PDF 透明黑应合成为白色，实得：{transparent_px}"
    )
    assert all(abs(a - b) <= 10 for a, b in zip(opaque_px, expected_opaque)), (
        f"merge={merge} {mode}->PDF 不透明区域颜色异常：实得 {opaque_px}，期望接近 {expected_opaque}"
    )


def test_image_to_pdf_single_mode_skips_copy_for_rgb(tmp_path, monkeypatch):
    """回归测试：RGB 单图导出 PDF 时不再调用 img.copy()。"""
    src = _make_png(tmp_path / "rgb.png", (12, 34, 56))
    out_dir = tmp_path / "single_rgb"

    def forbid_copy(self):
        raise AssertionError("ImageToPdfConverter._convert_single 处理 RGB 时不应调用 Image.copy()")

    events = []
    with monkeypatch.context() as mp:
        mp.setattr(Image.Image, "copy", forbid_copy)
        ImageToPdfConverter().convert(
            [src], str(out_dir), merge=False, on_finished=lambda ok, msg: events.append((ok, msg))
        )

    assert events and events[0][0] is True, f"单图 RGB 转 PDF 失败：{events}"
    pdf_path = out_dir / "rgb.pdf"
    assert pdf_path.exists()
    reader = PdfReader(str(pdf_path))
    assert len(reader.pages) == 1
    embedded = list(reader.pages[0].images)[0].image.convert("RGB")
    px = embedded.getpixel((0, 0))
    assert all(abs(a - b) <= 5 for a, b in zip(px, (12, 34, 56))), f"颜色异常：{px}"


def test_image_to_pdf_merge_mode_skips_copy_for_rgb_and_keeps_dpi(tmp_path, monkeypatch):
    """回归测试：RGB 合并导出 PDF 时不调用 Image.copy()，并保持 100.0 DPI 页面尺寸与正确页数。"""
    p1 = tmp_path / "rgb_1.jpg"
    p2 = tmp_path / "rgb_2.png"
    Image.new("RGB", (200, 100), (20, 60, 200)).save(p1, format="JPEG", quality=95)
    Image.new("RGB", (100, 300), (210, 40, 30)).save(p2, format="PNG")
    out = tmp_path / "nested" / "merged_rgb.pdf"

    def forbid_copy(self):
        raise AssertionError("ImageToPdfConverter._convert_merge 处理 RGB 时不应调用 Image.copy()")

    events = []
    with monkeypatch.context() as mp:
        mp.setattr(Image.Image, "copy", forbid_copy)
        ImageToPdfConverter().convert(
            [str(p1), str(p2)],
            str(out),
            merge=True,
            on_finished=lambda ok, msg: events.append((ok, msg)),
        )

    assert events == [(True, str(out))], f"合并 RGB 转 PDF 失败：{events}"
    assert out.exists()
    reader = PdfReader(str(out))
    assert len(reader.pages) == 2

    # 100.0 DPI -> points = pixels * 72.0 / 100.0
    assert float(reader.pages[0].mediabox.width) == pytest.approx(200 * 72.0 / 100.0, abs=0.1)
    assert float(reader.pages[0].mediabox.height) == pytest.approx(100 * 72.0 / 100.0, abs=0.1)
    assert float(reader.pages[1].mediabox.width) == pytest.approx(100 * 72.0 / 100.0, abs=0.1)
    assert float(reader.pages[1].mediabox.height) == pytest.approx(300 * 72.0 / 100.0, abs=0.1)

    px1 = list(reader.pages[0].images)[0].image.convert("RGB").getpixel((10, 10))
    px2 = list(reader.pages[1].images)[0].image.convert("RGB").getpixel((10, 10))
    assert all(abs(a - b) <= 10 for a, b in zip(px1, (20, 60, 200))), f"第 1 页颜色异常：{px1}"
    assert all(abs(a - b) <= 10 for a, b in zip(px2, (210, 40, 30))), f"第 2 页颜色异常：{px2}"


def test_image_to_pdf_merge_mode_mixed_modes_and_alpha_compositing(tmp_path):
    """回归测试：合并模式混合 RGB/RGBA/LA/透明 P/L/CMYK 时页数与白底合成效果正确。"""
    rgb_path = _make_png(tmp_path / "rgb.png", (15, 45, 220))
    rgba_path, rgba_expected = _make_transparent_png(tmp_path / "rgba.png", "RGBA")
    la_path, la_expected = _make_transparent_png(tmp_path / "la.png", "LA")
    p_path, p_expected = _make_transparent_png(tmp_path / "p_trans.png", "P_TRANSPARENT")
    l_path = tmp_path / "gray.png"
    Image.new("L", (16, 16), 140).save(l_path, format="PNG")
    cmyk_path = tmp_path / "cmyk.jpg"
    Image.new("CMYK", (16, 16), (0, 255, 255, 0)).save(cmyk_path, format="JPEG", quality=95)

    out = tmp_path / "mixed_merged.pdf"
    events = []
    ImageToPdfConverter().convert(
        [rgb_path, rgba_path, la_path, p_path, str(l_path), str(cmyk_path)],
        str(out),
        merge=True,
        on_finished=lambda ok, msg: events.append((ok, msg)),
    )

    assert events == [(True, str(out))], f"混合模式合并失败：{events}"
    reader = PdfReader(str(out))
    assert len(reader.pages) == 6

    for page_idx, expected_opaque in ((1, rgba_expected), (2, la_expected), (3, p_expected)):
        embedded = list(reader.pages[page_idx].images)[0].image.convert("RGB")
        transparent_px = embedded.getpixel((2, 8))
        opaque_px = embedded.getpixel((12, 8))
        assert all(c >= 250 for c in transparent_px), f"第 {page_idx + 1} 页透明区域应合成为白色：{transparent_px}"
        assert all(abs(a - b) <= 10 for a, b in zip(opaque_px, expected_opaque)), (
            f"第 {page_idx + 1} 页不透明区域颜色异常：实得 {opaque_px}，期望接近 {expected_opaque}"
        )


@pytest.mark.parametrize("failure_kind", ["missing", "corrupt"])
def test_image_to_pdf_merge_mid_batch_failure_is_atomic(tmp_path, failure_kind):
    """回归测试：合并中途遇到缺失或损坏图片时报告失败，不留下残缺 PDF，且不破坏已有输出文件。"""
    good_first = _make_png(tmp_path / "first.png", (255, 0, 0))
    good_last = _make_png(tmp_path / "last.png", (0, 0, 255))
    if failure_kind == "missing":
        bad_mid = str(tmp_path / "missing.png")
    else:
        corrupt_file = tmp_path / "corrupt.png"
        corrupt_file.write_bytes(b"not a valid image payload")
        bad_mid = str(corrupt_file)

    # 场景 1：目标文件原本不存在 -> 失败后不应残留残缺 PDF
    new_out = tmp_path / f"new_{failure_kind}.pdf"
    events_new = []
    ImageToPdfConverter().convert(
        [good_first, bad_mid, good_last],
        str(new_out),
        merge=True,
        on_finished=lambda ok, msg: events_new.append((ok, msg)),
    )
    assert len(events_new) == 1 and events_new[0][0] is False and events_new[0][1]
    assert not new_out.exists(), f"{failure_kind} 中途失败不应残留 PDF"

    # 场景 2：目标文件已存在 -> 失败后原有文件内容必须保持不变
    existing_out = tmp_path / f"existing_{failure_kind}.pdf"
    sentinel = b"%PDF-1.4\n%existing-sentinel-content\n"
    existing_out.write_bytes(sentinel)
    events_existing = []
    ImageToPdfConverter().convert(
        [good_first, bad_mid, good_last],
        str(existing_out),
        merge=True,
        on_finished=lambda ok, msg: events_existing.append((ok, msg)),
    )
    assert len(events_existing) == 1 and events_existing[0][0] is False and events_existing[0][1]
    assert existing_out.read_bytes() == sentinel, f"{failure_kind} 中途失败不应破坏已有目标文件"


def _extract_first_xobject_image(page):
    xobjects = page["/Resources"]["/XObject"].get_object()
    image_ref = next(iter(xobjects.values()))
    return image_ref.get_object()


def _make_jpeg_segment(marker: int, payload: bytes) -> bytes:
    seg_len = len(payload) + 2
    return bytes((0xFF, marker, (seg_len >> 8) & 0xFF, seg_len & 0xFF)) + payload


def _inject_jpeg_segments_after_soi(jpeg_bytes: bytes, *segments: bytes) -> bytes:
    assert jpeg_bytes[:2] == b"\xff\xd8"
    return jpeg_bytes[:2] + b"".join(segments) + jpeg_bytes[2:]


def _replace_sof0_and_sos_component_ids(jpeg_bytes: bytes, component_ids: tuple[int, int, int]) -> bytes:
    mut = bytearray(jpeg_bytes)
    sof0_idx = jpeg_bytes.find(b"\xff\xc0")
    sos_idx = jpeg_bytes.find(b"\xff\xda")
    assert sof0_idx != -1 and sos_idx != -1
    mut[sof0_idx + 10] = component_ids[0]
    mut[sof0_idx + 13] = component_ids[1]
    mut[sof0_idx + 16] = component_ids[2]
    mut[sos_idx + 5] = component_ids[0]
    mut[sos_idx + 7] = component_ids[1]
    mut[sos_idx + 9] = component_ids[2]
    return bytes(mut)


@pytest.mark.parametrize("merge", [True, False])
@pytest.mark.parametrize("orientation", [None, 1])
def test_image_to_pdf_baseline_rgb_jpeg_passthrough_skips_decode_and_reencode(
    tmp_path, monkeypatch, merge, orientation
):
    """回归测试：基线 RGB JPEG（无 EXIF 或方向=1）在合并/单图模式下零解码直通，纯净图字节一致、含 EXIF 图剥离元数据。"""
    src = tmp_path / f"photo_ori_{orientation}.jpg"
    img = Image.new("RGB", (180, 120), (35, 110, 210))
    for x in range(0, 180, 10):
        for y in range(0, 120, 10):
            img.putpixel((x, y), ((x * 3) % 256, (y * 5) % 256, (x + y) % 256))
    save_kwargs = {"format": "JPEG", "quality": 92}
    if orientation is not None:
        exif = img.getexif()
        exif[274] = orientation
        exif[271] = "CameraMakeSecret"
        save_kwargs["exif"] = exif
    img.save(src, **save_kwargs)
    raw_jpeg_bytes = src.read_bytes()

    def forbid_load(self):
        raise AssertionError("基线 RGB JPEG 直通路径不应调用 Image.Image.load()")

    def forbid_save(self, *args, **kwargs):
        raise AssertionError("基线 RGB JPEG 直通路径不应调用 Image.Image.save()")

    out_target = tmp_path / "merged.pdf" if merge else tmp_path / "single_out"
    events = []
    with monkeypatch.context() as mp:
        mp.setattr(Image.Image, "load", forbid_load)
        mp.setattr(Image.Image, "save", forbid_save)
        ImageToPdfConverter().convert(
            [str(src)],
            str(out_target),
            merge=merge,
            on_finished=lambda ok, msg: events.append((ok, msg)),
        )

    assert events and events[0][0] is True, f"直通转换失败：{events}"
    pdf_path = out_target if merge else out_target / f"{src.stem}.pdf"
    assert pdf_path.exists()

    reader = PdfReader(str(pdf_path))
    assert len(reader.pages) == 1
    page = reader.pages[0]
    assert float(page.mediabox.width) == pytest.approx(180 * 72.0 / 100.0, abs=0.1)
    assert float(page.mediabox.height) == pytest.approx(120 * 72.0 / 100.0, abs=0.1)

    xobj = _extract_first_xobject_image(page)
    assert xobj["/Filter"] == "/DCTDecode"
    assert xobj["/ColorSpace"] == "/DeviceRGB"
    assert int(xobj["/BitsPerComponent"]) == 8
    embedded_bytes = xobj.get_data()
    if orientation is None:
        assert embedded_bytes == raw_jpeg_bytes, "不含元数据段的纯净基线 RGB JPEG 嵌入字节必须与输入一致"
    else:
        assert len(embedded_bytes) < len(raw_jpeg_bytes), "含 EXIF 的基线 RGB JPEG 直通后应剥离元数据段"
        assert b"Exif\x00\x00" not in embedded_bytes
        assert b"CameraMakeSecret" not in embedded_bytes
        with Image.open(io.BytesIO(embedded_bytes)) as decoded:
            decoded.load()
            assert decoded.format == "JPEG"
            assert decoded.mode == "RGB"
            assert decoded.size == (180, 120)
            assert len(decoded.getexif()) == 0


@pytest.mark.parametrize("merge", [True, False])
def test_image_to_pdf_passthrough_strips_exif_gps_xmp_app2_com_without_decode(
    tmp_path, monkeypatch, merge
):
    """回归测试：含 EXIF/GPS/XMP/APP2/COM 元数据段的基线 RGB JPEG 走零解码直通，且嵌入流已剥离元数据并可正常解码。"""
    base_path = tmp_path / "base.jpg"
    img = Image.new("RGB", (96, 64), (50, 140, 220))
    exif = img.getexif()
    exif[274] = 1
    exif[271] = "SecretCameraMake"
    exif[34853] = {1: "N", 3: "W"}  # GPSInfo IFD
    img.save(base_path, format="JPEG", quality=92, exif=exif)

    xmp_seg = _make_jpeg_segment(
        0xE1, b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta>SecretXmpGpsPayload</x:xmpmeta>"
    )
    app2_seg = _make_jpeg_segment(0xE2, b"ICC_PROFILE\x00\x01\x01SecretIccProfilePayload")
    com_seg = _make_jpeg_segment(0xFE, b"SecretCommentMetadata")
    rich_bytes = _inject_jpeg_segments_after_soi(base_path.read_bytes(), xmp_seg, app2_seg, com_seg)

    src = tmp_path / "rich_metadata.jpg"
    src.write_bytes(rich_bytes)

    def forbid_load(self):
        raise AssertionError("含元数据基线 RGB JPEG 直通路径不应调用 Image.Image.load()")

    def forbid_save(self, *args, **kwargs):
        raise AssertionError("含元数据基线 RGB JPEG 直通路径不应调用 Image.Image.save()")

    out_target = tmp_path / "merged_stripped.pdf" if merge else tmp_path / "single_stripped"
    events = []
    with monkeypatch.context() as mp:
        mp.setattr(Image.Image, "load", forbid_load)
        mp.setattr(Image.Image, "save", forbid_save)
        ImageToPdfConverter().convert(
            [str(src)],
            str(out_target),
            merge=merge,
            on_finished=lambda ok, msg: events.append((ok, msg)),
        )

    assert events and events[0][0] is True, f"含元数据直通转换失败：{events}"
    pdf_path = out_target if merge else out_target / f"{src.stem}.pdf"
    xobj = _extract_first_xobject_image(PdfReader(str(pdf_path)).pages[0])
    embedded_bytes = xobj.get_data()

    assert len(embedded_bytes) < len(rich_bytes)
    for forbidden in (
        b"Exif\x00\x00",
        b"SecretCameraMake",
        b"SecretXmpGpsPayload",
        b"SecretIccProfilePayload",
        b"SecretCommentMetadata",
    ):
        assert forbidden not in embedded_bytes, f"元数据未被剥离：{forbidden!r}"

    with Image.open(io.BytesIO(embedded_bytes)) as decoded:
        decoded.load()
        assert decoded.format == "JPEG"
        assert decoded.mode == "RGB"
        assert decoded.size == (96, 64)
        assert len(decoded.getexif()) == 0
        assert "xmp" not in decoded.info
        assert "comment" not in decoded.info
        assert "icc_profile" not in decoded.info
        px = decoded.getpixel((10, 10))
        assert all(abs(a - b) <= 10 for a, b in zip(px, (50, 140, 220))), f"解码像素异常：{px}"


@pytest.mark.parametrize("merge", [True, False])
def test_image_to_pdf_adobe_app14_transform_1_allows_passthrough(tmp_path, monkeypatch, merge):
    """回归测试：带合法 Adobe APP14（transform=1, YCbCr）的基线 RGB JPEG 允许零解码直通。"""
    base_buf = io.BytesIO()
    Image.new("RGB", (64, 48), (180, 90, 40)).save(base_buf, format="JPEG", quality=90)
    app14_ycbcr = _make_jpeg_segment(0xEE, b"Adobe\x00\x64\x00\x00\x00\x00\x01")
    src_bytes = _inject_jpeg_segments_after_soi(base_buf.getvalue(), app14_ycbcr)

    src = tmp_path / "adobe_ycbcr.jpg"
    src.write_bytes(src_bytes)

    def forbid_load(self):
        raise AssertionError("Adobe APP14 transform=1 直通路径不应调用 Image.Image.load()")

    def forbid_save(self, *args, **kwargs):
        raise AssertionError("Adobe APP14 transform=1 直通路径不应调用 Image.Image.save()")

    out_target = tmp_path / "adobe_ycbcr.pdf" if merge else tmp_path / "single_adobe_ycbcr"
    events = []
    with monkeypatch.context() as mp:
        mp.setattr(Image.Image, "load", forbid_load)
        mp.setattr(Image.Image, "save", forbid_save)
        ImageToPdfConverter().convert(
            [str(src)],
            str(out_target),
            merge=merge,
            on_finished=lambda ok, msg: events.append((ok, msg)),
        )

    assert events and events[0][0] is True, f"Adobe APP14 transform=1 转换失败：{events}"
    pdf_path = out_target if merge else out_target / f"{src.stem}.pdf"
    xobj = _extract_first_xobject_image(PdfReader(str(pdf_path)).pages[0])
    assert xobj.get_data() == src_bytes


@pytest.mark.parametrize("merge", [True, False])
@pytest.mark.parametrize(
    "case_name",
    [
        "progressive_jpg",
        "grayscale_jpg",
        "cmyk_jpg",
        "exif_rotated_jpg",
        "adobe_app14_rgb_jpg",
        "non_standard_sof0_rgb_ids_jpg",
        "rgba_png",
        "webp",
    ],
)
def test_image_to_pdf_ineligible_inputs_fallback_safely(tmp_path, merge, case_name):
    """回归测试：渐进式/灰度/CMYK/EXIF旋转/Adobe RGB/非标准分量ID JPEG 及 PNG/WebP 均安全回退编码，不触发直通。"""
    if case_name == "progressive_jpg":
        src = tmp_path / "progressive.jpg"
        Image.new("RGB", (64, 48), (180, 40, 60)).save(src, format="JPEG", quality=90, progressive=True)
    elif case_name == "grayscale_jpg":
        src = tmp_path / "gray.jpg"
        Image.new("L", (64, 48), 160).save(src, format="JPEG", quality=90)
    elif case_name == "cmyk_jpg":
        src = tmp_path / "cmyk.jpg"
        Image.new("CMYK", (64, 48), (0, 255, 255, 0)).save(src, format="JPEG", quality=90)
    elif case_name == "exif_rotated_jpg":
        src = tmp_path / "rotated.jpg"
        img = Image.new("RGB", (64, 48), (40, 180, 90))
        exif = img.getexif()
        exif[274] = 6
        img.save(src, format="JPEG", quality=95, exif=exif)
    elif case_name == "adobe_app14_rgb_jpg":
        src = tmp_path / "adobe_rgb.jpg"
        buf = io.BytesIO()
        Image.new("RGB", (64, 48), (200, 40, 20)).save(buf, format="JPEG", quality=90)
        app14_rgb = _make_jpeg_segment(0xEE, b"Adobe\x00\x64\x00\x00\x00\x00\x00")
        src.write_bytes(_inject_jpeg_segments_after_soi(buf.getvalue(), app14_rgb))
    elif case_name == "non_standard_sof0_rgb_ids_jpg":
        src = tmp_path / "sof0_rgb_ids.jpg"
        buf = io.BytesIO()
        Image.new("RGB", (64, 48), (200, 40, 20)).save(buf, format="JPEG", quality=90)
        src.write_bytes(_replace_sof0_and_sos_component_ids(buf.getvalue(), (0x52, 0x47, 0x42)))
    elif case_name == "rgba_png":
        src = tmp_path / "alpha.png"
        _make_transparent_png(src, "RGBA")
    elif case_name == "webp":
        src = tmp_path / "sample.webp"
        Image.new("RGB", (64, 48), (30, 90, 210)).save(src, format="WEBP")
    else:
        raise AssertionError(f"Unknown case: {case_name}")

    raw_bytes = src.read_bytes()
    out_target = tmp_path / f"{case_name}.pdf" if merge else tmp_path / f"single_{case_name}"
    events = []
    ImageToPdfConverter().convert(
        [str(src)],
        str(out_target),
        merge=merge,
        on_finished=lambda ok, msg: events.append((ok, msg)),
    )

    assert events and events[0][0] is True, f"{case_name} (merge={merge}) 回退转换失败：{events}"
    pdf_path = out_target if merge else out_target / f"{src.stem}.pdf"
    assert pdf_path.exists()

    reader = PdfReader(str(pdf_path))
    assert len(reader.pages) == 1
    xobj = _extract_first_xobject_image(reader.pages[0])
    assert xobj["/Filter"] == "/DCTDecode"
    assert xobj["/ColorSpace"] == "/DeviceRGB"
    assert int(xobj["/BitsPerComponent"]) == 8
    assert xobj.get_data() != raw_bytes, f"{case_name} 不应走原始字节直通路径"


def test_image_to_pdf_truncated_jpeg_fails_safely_in_merge_and_single_modes(tmp_path):
    """回归测试：截断 JPEG 必须被直通校验拒绝，且在合并模式下原子回滚、单图模式下隔离失败。"""
    good_jpg = tmp_path / "good.jpg"
    Image.new("RGB", (80, 60), (20, 120, 200)).save(good_jpg, format="JPEG", quality=90)
    full_bytes = good_jpg.read_bytes()

    truncated_jpg = tmp_path / "truncated.jpg"
    truncated_jpg.write_bytes(full_bytes[:-20])

    # 合并模式：遇到截断 JPEG 失败且不产出残缺 PDF
    merged_out = tmp_path / "merged_truncated.pdf"
    merge_events = []
    ImageToPdfConverter().convert(
        [str(good_jpg), str(truncated_jpg)],
        str(merged_out),
        merge=True,
        on_finished=lambda ok, msg: merge_events.append((ok, msg)),
    )
    assert len(merge_events) == 1 and merge_events[0][0] is False
    assert not merged_out.exists(), "合并模式遇到截断 JPEG 不应残留 PDF"

    # 单文件模式：good.jpg 成功产出直通 PDF，truncated.jpg 独立失败且不产出 PDF
    single_dir = tmp_path / "single_truncated"
    single_events = []
    ImageToPdfConverter().convert(
        [str(good_jpg), str(truncated_jpg)],
        str(single_dir),
        merge=False,
        on_finished=lambda ok, msg: single_events.append((ok, msg)),
    )
    assert len(single_events) == 1 and single_events[0][0] is False
    assert "成功 1" in single_events[0][1] and "失败 1" in single_events[0][1]
    assert (single_dir / "good.pdf").exists()
    assert not (single_dir / "truncated.pdf").exists()
    good_xobj = _extract_first_xobject_image(PdfReader(str(single_dir / "good.pdf")).pages[0])
    assert good_xobj.get_data() == full_bytes


def test_baseline_rgb_jpeg_bytes_validator_rejects_malformed_and_unsupported_streams(tmp_path):
    """单元测试：校验原始 JPEG 字节流对 SOI/EOI/尾随垃圾/非基线帧/尺寸不匹配的严格校验。"""
    valid_path = tmp_path / "valid.jpg"
    Image.new("RGB", (32, 24), (10, 20, 30)).save(valid_path, format="JPEG", quality=88)
    valid_bytes = valid_path.read_bytes()

    prog_path = tmp_path / "prog.jpg"
    Image.new("RGB", (32, 24), (10, 20, 30)).save(prog_path, format="JPEG", quality=88, progressive=True)
    prog_bytes = prog_path.read_bytes()

    validate = ImageToPdfConverter._is_valid_baseline_rgb_jpeg_bytes
    assert validate(valid_bytes, expected_size=(32, 24)) is True
    assert validate(valid_bytes, expected_size=(64, 24)) is False
    assert validate(b"\x00\x00" + valid_bytes[2:]) is False  # bad SOI
    assert validate(valid_bytes[:-2]) is False  # missing EOI
    assert validate(valid_bytes + b"\x00") is False  # trailing garbage after EOI
    assert validate(prog_bytes, expected_size=(32, 24)) is False  # SOF2 progressive
    # SOF0 replaced with SOF1 (extended sequential)
    sof0_idx = valid_bytes.find(b"\xff\xc0")
    assert sof0_idx != -1
    sof1_bytes = valid_bytes[:sof0_idx] + b"\xff\xc1" + valid_bytes[sof0_idx + 2:]
    assert validate(sof1_bytes, expected_size=(32, 24)) is False
    # Truncated segment length inside header
    assert validate(b"\xff\xd8\xff\xe0\x00\x20\xff\xd9") is False
    # Valid SOI + EOI without SOF0/SOS
    assert validate(b"\xff\xd8\xff\xd9") is False

    # Non-standard SOF0 component IDs (e.g. 'R','G','B' or 0,1,2) must be rejected
    rgb_id_bytes = _replace_sof0_and_sos_component_ids(valid_bytes, (0x52, 0x47, 0x42))
    assert validate(rgb_id_bytes, expected_size=(32, 24)) is False
    zero_based_id_bytes = _replace_sof0_and_sos_component_ids(valid_bytes, (0, 1, 2))
    assert validate(zero_based_id_bytes, expected_size=(32, 24)) is False

    # Adobe APP14 transform validation: only transform=1 (YCbCr) is accepted
    app14_t1 = _make_jpeg_segment(0xEE, b"Adobe\x00\x64\x00\x00\x00\x00\x01")
    app14_t0 = _make_jpeg_segment(0xEE, b"Adobe\x00\x64\x00\x00\x00\x00\x00")
    app14_t2 = _make_jpeg_segment(0xEE, b"Adobe\x00\x64\x00\x00\x00\x00\x02")
    app14_short = _make_jpeg_segment(0xEE, b"Adobe\x00\x64")
    assert validate(_inject_jpeg_segments_after_soi(valid_bytes, app14_t1), expected_size=(32, 24)) is True
    assert validate(_inject_jpeg_segments_after_soi(valid_bytes, app14_t0), expected_size=(32, 24)) is False
    assert validate(_inject_jpeg_segments_after_soi(valid_bytes, app14_t2), expected_size=(32, 24)) is False
    assert validate(_inject_jpeg_segments_after_soi(valid_bytes, app14_short), expected_size=(32, 24)) is False

    # Sanitizer strips APP1 (EXIF/XMP), APP2, COM while keeping pure bytes identical
    sanitize = ImageToPdfConverter._sanitize_baseline_rgb_jpeg_bytes
    assert sanitize(valid_bytes, expected_size=(32, 24)) == valid_bytes
    with_meta = _inject_jpeg_segments_after_soi(
        valid_bytes,
        _make_jpeg_segment(0xE1, b"Exif\x00\x00fake-exif"),
        _make_jpeg_segment(0xE1, b"http://ns.adobe.com/xap/1.0/\x00fake-xmp"),
        _make_jpeg_segment(0xE2, b"ICC_PROFILE\x00\x01\x01fake-icc"),
        _make_jpeg_segment(0xFE, b"fake-comment"),
    )
    cleaned = sanitize(with_meta, expected_size=(32, 24))
    assert cleaned == valid_bytes


# ---------- 12. ColorExtractor：纯色图取主色（内存分析，无产出文件） ----------


def test_color_extractor_dominant_color_of_solid_image(tmp_path):
    src = _make_png(tmp_path / "solid.png", (255, 0, 0))

    events = []
    ColorExtractor().extract(
        src, n_colors=4, on_finished=lambda res, err: events.append((res, err))
    )

    assert len(events) == 1, "on_finished 必须恰好一次"
    results, err = events[0]
    assert err == "", f"不应报错：{err}"
    assert results, "纯色图必须能提出颜色"

    assert len(results) <= 4, "结果数不得超过 n_colors"
    for item in results:
        assert re.fullmatch(r"#[0-9a-f]{6}", item["hex"]), f"hex 格式非法：{item}"
        assert 0 < item["proportion"] <= 1, f"占比越界：{item}"

    # 纯色图：主色应占绝对多数，且就是红色系
    assert results[0]["proportion"] > 0.9, f"主色占比异常：{results}"
    assert results[0]["hex"].startswith("#ff"), f"主色不是红色系：{results[0]}"


def test_color_extractor_reports_missing_image(tmp_path):
    events = []
    ColorExtractor().extract(
        str(tmp_path / "nope.png"), on_finished=lambda res, err: events.append((res, err))
    )

    assert len(events) == 1
    results, err = events[0]
    assert results == [] and err, f"缺图应报空结果+错误：{(results, err)}"


@pytest.mark.parametrize(
    ("filename", "mode", "size", "color", "save_kwargs", "expected_channel"),
    [
        ("large.jpg", "RGB", (1600, 1200), (220, 30, 30), {"format": "JPEG", "quality": 90}, "r"),
        ("small.jpg", "RGB", (64, 64), (30, 200, 40), {"format": "JPEG", "quality": 90}, "g"),
        ("gray.jpg", "L", (800, 600), 180, {"format": "JPEG", "quality": 90}, "gray"),
        ("cmyk.jpg", "CMYK", (800, 600), (0, 255, 255, 0), {"format": "JPEG", "quality": 90}, "r"),
        ("rgb.png", "RGB", (200, 200), (30, 40, 220), {"format": "PNG"}, "b"),
        ("alpha.png", "RGBA", (200, 200), (20, 210, 40, 180), {"format": "PNG"}, "g"),
        ("palette.png", "P", (200, 200), None, {"format": "PNG"}, "r"),
    ],
)
def test_color_extractor_supports_common_image_formats_and_modes(
    tmp_path, filename, mode, size, color, save_kwargs, expected_channel
):
    path = tmp_path / filename
    if mode == "P":
        img = Image.new("RGB", size, (230, 20, 20)).convert("P", palette=Image.Palette.ADAPTIVE)
    else:
        img = Image.new(mode, size, color)
    img.save(path, **save_kwargs)

    events = []
    logs = []
    ColorExtractor().extract(
        str(path),
        n_colors=4,
        on_log=logs.append,
        on_finished=lambda res, err: events.append((res, err)),
    )

    assert len(events) == 1, "on_finished 必须恰好调用一次"
    results, err = events[0]
    assert err == "", f"{filename} 不应报错：{err}"
    assert results, f"{filename} 必须提取出至少一种颜色"
    assert len(results) <= 4
    assert any("提取完成" in msg for msg in logs), f"缺少完成日志：{logs}"

    for item in results:
        assert set(item.keys()) == {"rgb", "hex", "proportion"}, f"字段契约不符：{item}"
        r, g, b = item["rgb"]
        assert all(isinstance(v, int) and 0 <= v <= 255 for v in (r, g, b)), f"RGB 非法：{item}"
        assert re.fullmatch(r"#[0-9a-f]{6}", item["hex"]), f"hex 格式非法：{item}"
        assert item["hex"] == f"#{r:02x}{g:02x}{b:02x}", f"rgb 与 hex 不一致：{item}"
        assert 0 < item["proportion"] <= 1, f"占比越界：{item}"

    top_r, top_g, top_b = results[0]["rgb"]
    assert results[0]["proportion"] > 0.85, f"{filename} 主色占比异常：{results}"
    if expected_channel == "r":
        assert top_r > 180 and top_g < 80 and top_b < 80, f"{filename} 主色应偏红：{results[0]}"
    elif expected_channel == "g":
        assert top_g > 150 and top_r < 80 and top_b < 80, f"{filename} 主色应偏绿：{results[0]}"
    elif expected_channel == "b":
        assert top_b > 180 and top_r < 80 and top_g < 80, f"{filename} 主色应偏蓝：{results[0]}"
    elif expected_channel == "gray":
        assert abs(top_r - top_g) <= 5 and abs(top_g - top_b) <= 5 and top_r > 140, (
            f"{filename} 主色应为浅灰：{results[0]}"
        )


def test_color_extractor_invokes_draft_before_resize_for_jpeg(tmp_path, monkeypatch):
    """回归测试：确保 ColorExtractor 在 resize 前调用 img.draft('RGB', (150, 150)) 以触发 JPEG DCT 降采样。"""
    from PIL import JpegImagePlugin

    jpg_path = tmp_path / "large_4k_like.jpg"
    Image.new("RGB", (1600, 1200), (200, 50, 50)).save(jpg_path, format="JPEG", quality=90)

    call_order = []
    draft_calls = []
    resize_input_sizes = []

    orig_draft = JpegImagePlugin.JpegImageFile.draft
    orig_resize = Image.Image.resize

    def spy_draft(self, mode, size):
        call_order.append("draft")
        draft_calls.append((mode, size))
        return orig_draft(self, mode, size)

    def spy_resize(self, size, *args, **kwargs):
        call_order.append("resize")
        resize_input_sizes.append(self.size)
        return orig_resize(self, size, *args, **kwargs)

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "draft", spy_draft)
    monkeypatch.setattr(Image.Image, "resize", spy_resize)

    events = []
    ColorExtractor().extract(
        str(jpg_path), n_colors=4, on_finished=lambda res, err: events.append((res, err))
    )

    assert len(events) == 1
    results, err = events[0]
    assert err == "" and results
    assert draft_calls == [("RGB", (150, 150))], f"应调用 draft('RGB', (150, 150))，实得：{draft_calls}"
    assert call_order[:2] == ["draft", "resize"], f"draft 必须在 resize 之前调用，实得顺序：{call_order}"
    assert resize_input_sizes, "应调用 resize"
    decoded_w, decoded_h = resize_input_sizes[0]
    assert decoded_w < 1600 and decoded_h < 1200, (
        f"JPEG 在 resize 前应已完成 DCT 降采样，实得尺寸：{resize_input_sizes[0]}"
    )


# ---------- 13. PDFPageRenderer：多页命名 + 页范围截断 + GS 回退 ----------


def test_render_multi_page_naming(tmp_path):
    if not PDFPageRenderer.is_available():
        pytest.skip("PyMuPDF 缺失")

    src = _make_pdf(tmp_path / "multi.pdf", 3)
    out = tmp_path / "out"

    events = []
    PDFPageRenderer().render_all(
        [src],
        str(out),
        dpi=72,
        output_format="png",
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(1, 0)], f"载荷异常：{events}"
    names = sorted(p.name for p in (out / "multi_pages").glob("page_*.png"))
    assert names == ["page_0001.png", "page_0002.png", "page_0003.png"], (
        f"命名/页数不符：{names}"
    )
    assert all((out / "multi_pages" / n).stat().st_size > 0 for n in names), "有空图片"


def test_render_page_range_is_zero_based_half_open(tmp_path):
    """page_range 契约：0 基半开区间 [start, end)，文件名仍 1 基补零。

    这里锁死语义——若有人改成闭区间或 1 基，文件集合会变。
    """
    if not PDFPageRenderer.is_available():
        pytest.skip("PyMuPDF 缺失")

    src = _make_pdf(tmp_path / "range.pdf", 4)
    out = tmp_path / "out"

    events = []
    PDFPageRenderer().render_all(
        [src],
        str(out),
        dpi=72,
        output_format="png",
        page_range=(1, 3),
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(1, 0)], f"载荷异常：{events}"
    names = sorted(p.name for p in (out / "range_pages").glob("page_*.png"))
    assert names == ["page_0002.png", "page_0003.png"], (
        f"page_range=(1,3) 应只出第 2、3 页，实得 {names}"
    )


def test_render_with_ghostscript_flag_falls_back_to_pymupdf(tmp_path):
    """本机无 Ghostscript：开启 GS 应静默回退 PyMuPDF 并成功，而非整体失败。"""
    if not PDFPageRenderer.is_available():
        pytest.skip("PyMuPDF 缺失")

    renderer = PDFPageRenderer()
    if renderer.is_gs_available():
        pytest.skip("本机已装 Ghostscript，本回退用例不适用")

    src = _make_pdf(tmp_path / "fb.pdf", 2)
    out = tmp_path / "out"
    logs, events = [], []
    renderer.render_all(
        [src],
        str(out),
        dpi=72,
        output_format="png",
        use_ghostscript=True,
        on_log=logs.append,
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(1, 0)], f"GS 缺失应回退并成功，实得：{events}"
    names = sorted(p.name for p in (out / "fb_pages").glob("page_*.png"))
    assert len(names) == 2, f"回退渲染页数不足：{names}"


def test_render_with_ghostscript_produces_png_when_installed(tmp_path):
    renderer = PDFPageRenderer()
    if not renderer.is_gs_available():
        pytest.skip("Ghostscript 未装，正向用例不适用")

    src = _make_pdf(tmp_path / "gs.pdf", 2)
    out = tmp_path / "page0.png"
    ok = renderer.render_with_ghostscript(src, 0, str(out), dpi=72)

    assert ok, "GS 渲染应返回 True"
    assert out.exists() and out.stat().st_size > 0, "未产出图片"
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", "不是 PNG"


def test_ghostscript_compresses_pdf_when_installed(tmp_path):
    renderer = PDFPageRenderer()
    if not renderer.is_gs_available():
        pytest.skip("Ghostscript 未装，正向用例不适用")

    pdf = _make_pdf(tmp_path / "doc.pdf", 2)
    compressor = GhostscriptCompressor()
    events = []
    compressor.finished.connect(lambda ok, fail: events.append((ok, fail)))
    compressor.compress([pdf], "/screen", gs_path=renderer.gs_tool.get_path())

    assert events == [(1, 0)], f"载荷异常：{events}"
    out = tmp_path / "Compressed" / "doc_compressed.pdf"
    assert out.exists() and out.stat().st_size > 0, "未产出压缩产物"
    assert out.read_bytes()[:4] == b"%PDF", "产物不是 PDF"


def test_render_empty_input_reports_zero(tmp_path):
    events = []
    PDFPageRenderer().render_all(
        [],
        str(tmp_path / "out"),
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(0, 0)], f"空输入应报 (0,0)：{events}"
