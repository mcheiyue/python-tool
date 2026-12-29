import copy
from io import BytesIO
import os

from fontTools import ttLib
from fpdf import FPDF
from fpdf.fonts import SubsetMap, TTFFont

from core.batch import run as batch_run
from core.features.text.font_finder import FontFinder


def _load_font_template(font_name: str, font_path: str) -> tuple[bytes, TTFFont]:
    """按批次读取字体字节并一次性探测 TTFFont 模板元数据，完成后立即关闭底层句柄。"""
    with open(font_path, "rb") as f:
        font_bytes = f.read()

    probe_pdf = FPDF()
    probe_pdf.add_font(font_name, "", font_path)
    fontkey = font_name.lower()
    template = probe_pdf.fonts.get(fontkey)
    if not isinstance(template, TTFFont):
        raise ValueError(f"未能获取字体模板: {font_name}")

    template.close()
    return font_bytes, template


def _attach_cloned_font(pdf: FPDF, template: TTFFont, font_bytes: bytes) -> None:
    """从模板克隆隔离的 TTFFont 实例并注册到目标 PDF，避免重复解析字体表。"""
    clone = TTFFont.__new__(TTFFont)
    clone.i = len(pdf.fonts) + 1
    clone.type = "TTF"
    clone.ttffile = template.ttffile
    clone.is_compressed = template.is_compressed
    clone._hbfont = None
    clone.fontkey = template.fontkey
    clone.biggest_size_pt = 0
    clone.collection_font_number = template.collection_font_number

    clone.is_cff = template.is_cff
    clone.is_cid_keyed = template.is_cid_keyed
    clone.is_symbol = template.is_symbol
    clone.cff_ros = template.cff_ros
    clone.scale = template.scale

    clone.name = template.name
    clone.up = template.up
    clone.ut = template.ut
    clone.sp = template.sp
    clone.ss = template.ss
    clone.emphasis = template.emphasis
    clone.palette_index = template.palette_index
    clone.color_font = None

    clone.cmap = template.cmap
    clone.glyph_ids = template.glyph_ids
    clone.cw = copy.copy(template.cw)
    clone.desc = copy.copy(template.desc)
    clone.missing_glyphs = []

    ttfont = ttLib.TTFont(
        BytesIO(font_bytes),
        recalcTimestamp=False,
        fontNumber=template.collection_font_number,
        lazy=True,
    )
    try:
        if clone.is_compressed:
            ttfont.flavor = None
        clone.ttfont = ttfont
        clone.subset = SubsetMap(clone)
    except Exception:
        ttfont.close()
        raise

    pdf.fonts[clone.fontkey] = clone
    if clone.is_cff and clone.is_cid_keyed:
        pdf._set_min_pdf_version("1.6")


class TxtConverter:
    def __init__(self):
        self._is_running = True

    def stop(self):
        self._is_running = False

    def convert(self, files, output_dir=None, *, on_log=None, on_progress=None, on_finished=None):
        def log(msg):
            if on_log:
                on_log(msg)

        self._is_running = True
        files = list(files)

        # 尝试使用系统 CJK 字体
        font_info = FontFinder.find_cjk_font()
        font_path = None
        font_name = "Arial"  # 默认回退
        font_bytes = None
        font_template = None

        if font_info:
            font_path, font_name = font_info
            log(f"✅ 使用字体: {font_name}")
            if files:
                try:
                    font_bytes, font_template = _load_font_template(font_name, font_path)
                except Exception as e:
                    log(f"字体加载失败: {e}")
                    font_path = None
                    font_name = "Arial"
                    font_bytes = None
                    font_template = None
        else:
            log("⚠️ 未找到中文字体，中文可能会显示为乱码。")

        def worker(file_path):
            pdf = FPDF()
            pdf.add_page()

            if font_template is not None and font_bytes is not None:
                try:
                    _attach_cloned_font(pdf, font_template, font_bytes)
                    pdf.set_font(font_name, size=12)
                except Exception:
                    try:
                        pdf.add_font(font_name, "", font_path)
                        pdf.set_font(font_name, size=12)
                    except Exception as e:
                        log(f"字体加载失败: {e}")
                        pdf.set_font("Arial", size=12)
            elif font_path:
                try:
                    pdf.add_font(font_name, "", font_path)
                    pdf.set_font(font_name, size=12)
                except Exception as e:
                    log(f"字体加载失败: {e}")
                    pdf.set_font("Arial", size=12)
            else:
                pdf.set_font("Arial", size=12)

            # 读取文件内容，尝试 UTF-8 然后 GBK
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    content = f.read()
            except UnicodeDecodeError:
                try:
                    with open(file_path, 'r', encoding='gbk') as f:
                        content = f.read()
                except Exception as e:
                    raise Exception(f"无法读取文件编码: {e}")

            # 写入 PDF（multi_cell 自动换行）
            pdf.multi_cell(0, 10, text=content)

            if output_dir:
                out_name = os.path.join(output_dir, os.path.splitext(os.path.basename(file_path))[0] + ".pdf")
            else:
                out_name = os.path.splitext(file_path)[0] + ".pdf"

            pdf.output(out_name)
            log(f"成功: {out_name}")

        progress_cb = (
            (lambda cur, total, path: on_progress(cur, total, os.path.basename(path)))
            if on_progress
            else None
        )

        try:
            success, fail = batch_run(
                files,
                worker,
                on_progress=progress_cb,
                on_log=on_log,
                should_stop=lambda: not self._is_running,
            )
        finally:
            self._is_running = False
            font_bytes = None
            font_template = None

        if on_finished:
            on_finished(success, fail)
