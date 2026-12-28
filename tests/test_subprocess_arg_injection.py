"""回归测试：验证 7 个 Ghostscript / Pandoc 子进程封装对前导短横线文件名的参数注入防护。"""

import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

from core.engines.pdf.ghostscript import GhostscriptCompressor
from core.features.office.word_converter import WordConverter
from core.features.pdf.pdf_page_renderer import PDFPageRenderer
from core.features.text.markdown_converter import MarkdownConverter
from core.features.text.markdown_pdf_pandoc import PandocMarkdownToPdf
from core.utils.subprocess_paths import (
    normalize_optional_subprocess_path,
    normalize_subprocess_path,
)


class _StubExternalTool:
    def __init__(self, exe_path: str):
        self._exe_path = exe_path
        self.is_disabled = False

    def check_installed(self) -> bool:
        return True

    def get_path(self) -> str:
        return self._exe_path


def _assert_safe_positional_input(cmd: list[str], raw_input: str, expected_abs_input: str):
    assert "--" in cmd, f"命令缺少 '--' 选项终止符: {cmd}"
    sep_idx = cmd.index("--")
    assert cmd[sep_idx + 1 :] == [expected_abs_input], (
        f"'--' 后应仅包含规范化的位置输入路径，实际为: {cmd[sep_idx + 1 :]}"
    )
    assert raw_input not in cmd[:sep_idx], (
        f"'--' 之前出现了未规范化的原始输入路径 {raw_input!r}: {cmd}"
    )
    assert os.path.isabs(expected_abs_input)
    assert not expected_abs_input.startswith("-")


def test_normalize_subprocess_path_helpers(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    raw = "-sOutputFile=canary.pdf"
    normalized = normalize_subprocess_path(raw)
    assert normalized == os.path.abspath(raw)
    assert os.path.isabs(normalized)
    assert not normalized.startswith("-")
    assert normalize_subprocess_path(Path(raw)) == normalized

    assert normalize_optional_subprocess_path(None) is None
    assert normalize_optional_subprocess_path("") is None
    assert normalize_optional_subprocess_path(raw) == normalized


def test_ghostscript_compressor_normalizes_paths_uses_terminator_and_safer(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    raw_input = "-sOutputFile=canary.pdf"
    (tmp_path / raw_input).write_bytes(b"%PDF-1.4\n")
    fake_gs = tmp_path / "fake_gs"
    fake_gs.write_text("#!/bin/sh\n", encoding="utf-8")

    captured = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = kwargs
        out_arg = next(a for a in cmd if a.startswith("-sOutputFile="))
        out_file = out_arg.split("=", 1)[1]
        Path(out_file).write_bytes(b"%PDF-1.4\ncompressed\n")
        proc = MagicMock()
        proc.communicate.return_value = (b"", b"")
        proc.returncode = 0
        return proc

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    compressor = GhostscriptCompressor()
    produced = compressor.compress([raw_input], "/ebook", gs_path=str(fake_gs))

    cmd = captured["cmd"]
    assert captured["kwargs"].get("shell") is not True
    assert "-dSAFER" in cmd
    expected_input = os.path.abspath(raw_input)
    expected_output = os.path.abspath(
        os.path.join("Compressed", "-sOutputFile=canary_compressed.pdf")
    )
    assert f"-sOutputFile={expected_output}" in cmd
    _assert_safe_positional_input(cmd, raw_input, expected_input)
    assert len(produced) == 1


def test_pdf_page_renderer_ghostscript_normalizes_paths_and_uses_terminator(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    raw_input = "-sOutputFile=canary.pdf"
    raw_output = "-page_0001.png"
    (tmp_path / raw_input).write_bytes(b"%PDF-1.4\n")

    captured = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = kwargs
        proc = MagicMock()
        proc.communicate.return_value = (b"", b"")
        proc.returncode = 0
        return proc

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    renderer = PDFPageRenderer()
    renderer.gs_tool = _StubExternalTool("/usr/bin/gs")
    ok = renderer.render_with_ghostscript(raw_input, 0, raw_output, dpi=150, output_format="png")

    assert ok is True
    cmd = captured["cmd"]
    assert captured["kwargs"].get("shell") is not True
    assert "-dSAFER" in cmd
    assert f"-sOutputFile={os.path.abspath(raw_output)}" in cmd
    _assert_safe_positional_input(cmd, raw_input, os.path.abspath(raw_input))


def test_pandoc_markdown_to_pdf_normalizes_paths_and_uses_terminator(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    raw_input = "--output=canary.md"
    raw_output = "-canary.pdf"
    raw_template = "--evil-template.tex"
    (tmp_path / raw_input).write_text("# hi\n", encoding="utf-8")
    (tmp_path / raw_template).write_text("$body$", encoding="utf-8")

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = kwargs
        res = MagicMock()
        res.returncode = 0
        res.stderr = b""
        return res

    monkeypatch.setattr(subprocess, "run", fake_run)

    converter = PandocMarkdownToPdf()
    converter.pandoc_tool = _StubExternalTool("/usr/bin/pandoc")
    monkeypatch.setattr(converter, "_check_pdf_engine", lambda engine: True)

    ok = converter._convert_single(
        raw_input,
        raw_output,
        enable_math=True,
        enable_highlight=True,
        pdf_engine="xelatex",
        template=raw_template,
        log=lambda _msg: None,
    )

    assert ok is True
    cmd = captured["cmd"]
    assert captured["kwargs"].get("shell") is not True
    out_idx = cmd.index("-o")
    assert cmd[out_idx + 1] == os.path.abspath(raw_output)
    tpl_idx = cmd.index("--template")
    assert cmd[tpl_idx + 1] == os.path.abspath(raw_template)
    assert out_idx < cmd.index("--")
    assert tpl_idx < cmd.index("--")
    _assert_safe_positional_input(cmd, raw_input, os.path.abspath(raw_input))


def test_markdown_converter_md_to_html_pandoc_normalizes_paths_and_uses_terminator(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    raw_input = "--output=canary.md"
    raw_output = "-canary.html"
    (tmp_path / raw_input).write_text("# hi\n", encoding="utf-8")

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = kwargs
        out_path = cmd[cmd.index("-o") + 1]
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("<!DOCTYPE html><html><head><title>t</title></head><body><p>hi</p></body></html>")
        return MagicMock(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    converter = MarkdownConverter()
    converter.pandoc_tool = _StubExternalTool("/usr/bin/pandoc")
    ok = converter._md_to_html_pandoc(raw_input, raw_output, lambda _msg: None)

    assert ok is True
    cmd = captured["cmd"]
    assert captured["kwargs"].get("shell") is not True
    out_idx = cmd.index("-o")
    assert cmd[out_idx + 1] == os.path.abspath(raw_output)
    assert out_idx < cmd.index("--")
    _assert_safe_positional_input(cmd, raw_input, os.path.abspath(raw_input))


def test_markdown_converter_html_to_md_pandoc_normalizes_paths_and_uses_terminator(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    raw_input = "--output=canary.html"
    raw_output = "-canary.md"
    (tmp_path / raw_input).write_text("<p>hi</p>\n", encoding="utf-8")

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = kwargs
        return MagicMock(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    converter = MarkdownConverter()
    converter.pandoc_tool = _StubExternalTool("/usr/bin/pandoc")
    ok = converter._html_to_md_pandoc(raw_input, raw_output, lambda _msg: None)

    assert ok is True
    cmd = captured["cmd"]
    assert captured["kwargs"].get("shell") is not True
    out_idx = cmd.index("-o")
    assert cmd[out_idx + 1] == os.path.abspath(raw_output)
    assert out_idx < cmd.index("--")
    _assert_safe_positional_input(cmd, raw_input, os.path.abspath(raw_input))


def test_word_converter_docx_to_md_pandoc_normalizes_paths_and_uses_terminator(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    raw_input = "--output=canary.docx"
    raw_output = "-canary.md"
    (tmp_path / raw_input).write_bytes(b"PK\x03\x04")

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = kwargs
        return MagicMock(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    converter = WordConverter()
    converter.pandoc_tool = _StubExternalTool("/usr/bin/pandoc")
    ok = converter._docx_to_md_pandoc(raw_input, raw_output)

    assert ok is True
    cmd = captured["cmd"]
    assert captured["kwargs"].get("shell") is not True
    expected_output = os.path.abspath(raw_output)
    expected_media = os.path.abspath(os.path.join(os.path.dirname(expected_output), "media"))
    out_idx = cmd.index("-o")
    assert cmd[out_idx + 1] == expected_output
    assert f"--extract-media={expected_media}" in cmd
    assert cmd.index(f"--extract-media={expected_media}") < cmd.index("--")
    _assert_safe_positional_input(cmd, raw_input, os.path.abspath(raw_input))


def test_word_converter_md_to_docx_pandoc_normalizes_paths_and_uses_terminator(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    raw_input = "--output=canary.md"
    raw_output = "-canary.docx"
    raw_ref = "--ref-style.docx"
    (tmp_path / raw_input).write_text("# hi\n", encoding="utf-8")
    (tmp_path / raw_ref).write_bytes(b"PK\x03\x04")

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = kwargs
        return MagicMock(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    converter = WordConverter()
    converter.pandoc_tool = _StubExternalTool("/usr/bin/pandoc")
    ok = converter._md_to_docx_pandoc(raw_input, raw_output, reference_doc=raw_ref)

    assert ok is True
    cmd = captured["cmd"]
    assert captured["kwargs"].get("shell") is not True
    out_idx = cmd.index("-o")
    assert cmd[out_idx + 1] == os.path.abspath(raw_output)
    expected_ref_flag = f"--reference-doc={os.path.abspath(raw_ref)}"
    assert expected_ref_flag in cmd
    assert cmd.index(expected_ref_flag) < cmd.index("--")
    _assert_safe_positional_input(cmd, raw_input, os.path.abspath(raw_input))
