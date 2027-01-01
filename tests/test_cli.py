import json
import subprocess
import sys
from pathlib import Path

import pytest

from PIL import Image
from pypdf import PdfReader, PdfWriter


def _make_pdf(path, pages=1):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    with path.open("wb") as stream:
        writer.write(stream)


def _run_cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "app.cli", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_import_does_not_load_qt():
    completed = subprocess.run(
        [sys.executable, "-c", "import sys; import app.cli; print('PyQt6' in sys.modules)"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "False"


_HEAVY_THIRD_PARTY_MODULES = ("PIL", "pypdf", "vtracer", "fontTools", "fpdf")


def test_cli_import_does_not_load_heavy_dependencies():
    code = (
        "import json, sys; "
        "import app.cli; "
        f"heavy = [m for m in {_HEAVY_THIRD_PARTY_MODULES!r} if m in sys.modules]; "
        "print(json.dumps(heavy))"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(__file__).resolve().parents[1],
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == []


def test_cli_help_does_not_load_heavy_dependencies():
    repo_root = Path(__file__).resolve().parents[1]
    cli_help = subprocess.run(
        [sys.executable, str(repo_root / "cli_main.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
        cwd=repo_root,
    )
    assert cli_help.returncode == 0, cli_help.stderr
    assert "office-toolkit" in cli_help.stdout

    code = (
        "import contextlib, io, json, sys; "
        "import app.cli; "
        "buf = io.StringIO(); "
        "code = None\n"
        "try:\n"
        "    with contextlib.redirect_stdout(buf):\n"
        "        app.cli.main(['--help'])\n"
        "except SystemExit as exc:\n"
        "    code = exc.code\n"
        f"heavy = [m for m in {_HEAVY_THIRD_PARTY_MODULES!r} if m in sys.modules]; "
        "print(json.dumps({'code': code, 'heavy': heavy, 'has_usage': 'office-toolkit' in buf.getvalue()}))"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        cwd=repo_root,
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload == {"code": 0, "heavy": [], "has_usage": True}


def test_cli_files_rename_preview_does_not_load_heavy_dependencies(tmp_path):
    repo_root = Path(__file__).resolve().parents[1]
    source = tmp_path / "a.txt"
    source.write_text("hello", encoding="utf-8")

    cli_run = subprocess.run(
        [
            sys.executable,
            str(repo_root / "cli_main.py"),
            "files-rename-preview",
            str(source),
            "--template",
            "{index3}_{name}.{ext}",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=repo_root,
    )
    assert cli_run.returncode == 0, cli_run.stderr
    cli_result = json.loads(cli_run.stdout)
    assert cli_result["status"] == "success"
    assert cli_result["data"]["plan"][0]["new_name"] == "001_a.txt"

    code = (
        "import contextlib, io, json, sys\n"
        "import app.cli\n"
        "buf = io.StringIO()\n"
        f"argv = ['files-rename-preview', {str(source)!r}, '--template', '{{index3}}_{{name}}.{{ext}}', '--json']\n"
        "with contextlib.redirect_stdout(buf):\n"
        "    rc = app.cli.main(argv)\n"
        f"heavy = [m for m in {_HEAVY_THIRD_PARTY_MODULES!r} if m in sys.modules]\n"
        "print(json.dumps({'rc': rc, 'result': json.loads(buf.getvalue()), 'heavy': heavy}))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        cwd=repo_root,
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["rc"] == 0
    assert payload["result"]["status"] == "success"
    assert payload["result"]["data"]["plan"][0]["new_name"] == "001_a.txt"
    assert payload["heavy"] == []


def test_cli_missing_optional_dependency_only_fails_matching_subcommand(tmp_path):
    repo_root = Path(__file__).resolve().parents[1]
    sample = tmp_path / "a.txt"
    sample.write_text("hello", encoding="utf-8")
    out_pdf = tmp_path / "merged.pdf"

    code = (
        "import contextlib, io, json, sys\n"
        "sys.modules['pypdf'] = None\n"
        "import app.cli\n"
        "help_code = None\n"
        "try:\n"
        "    with contextlib.redirect_stdout(io.StringIO()):\n"
        "        app.cli.main(['--help'])\n"
        "except SystemExit as exc:\n"
        "    help_code = exc.code\n"
        "rename_buf = io.StringIO()\n"
        "with contextlib.redirect_stdout(rename_buf):\n"
        f"    rename_rc = app.cli.main(['files-rename-preview', {str(sample)!r}, '--template', '{{index3}}_{{name}}.{{ext}}', '--json'])\n"
        "merge_buf = io.StringIO()\n"
        "with contextlib.redirect_stdout(merge_buf):\n"
        f"    merge_rc = app.cli.main(['merge', {str(sample)!r}, '--output', {str(out_pdf)!r}, '--json'])\n"
        "print(json.dumps({\n"
        "    'help_code': help_code,\n"
        "    'rename_rc': rename_rc,\n"
        "    'rename_status': json.loads(rename_buf.getvalue())['status'],\n"
        "    'merge_rc': merge_rc,\n"
        "    'merge_result': json.loads(merge_buf.getvalue()),\n"
        "}))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        cwd=repo_root,
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["help_code"] == 0
    assert payload["rename_rc"] == 0
    assert payload["rename_status"] == "success"
    assert payload["merge_rc"] == 1
    assert payload["merge_result"]["status"] == "failed"
    assert "pypdf" in payload["merge_result"]["message"]


def test_cli_merge_returns_json_and_publishes_output(tmp_path):
    first = tmp_path / "first.pdf"
    second = tmp_path / "second.pdf"
    output = tmp_path / "merged.pdf"
    _make_pdf(first, 1)
    _make_pdf(second, 2)

    completed = _run_cli(
        "merge", str(first), str(second), "--output", str(output), "--json"
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.isascii(), "JSON stdout must be independent of Windows code page"
    assert json.loads(completed.stdout) == {
        "status": "success",
        "message": "成功合并 2 个文件",
        "outputs": [str(output)],
        "succeeded": 2,
        "failed": 0,
    }
    assert len(PdfReader(str(output)).pages) == 3


def test_cli_split_returns_output_paths(tmp_path):
    source = tmp_path / "source.pdf"
    output_dir = tmp_path / "parts"
    _make_pdf(source, 3)

    completed = _run_cli(
        "split", str(source), "1-2,3", "--output", str(output_dir), "--json"
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["succeeded"] == 2
    assert sorted(result["outputs"]) == sorted(
        str(path) for path in output_dir.glob("*.pdf")
    )


def test_cli_extract_images_reports_created_files(tmp_path):
    source = tmp_path / "photos.pdf"
    output_dir = tmp_path / "images"
    with Image.new("RGB", (24, 24), "red") as image:
        image.save(source, "PDF")

    completed = _run_cli(
        "extract-images", str(source), "--output", str(output_dir), "--json"
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["succeeded"] == 1
    assert result["outputs"]
    assert all(Path(path).is_file() for path in result["outputs"])


def test_cli_image_convert_returns_failure_for_missing_input(tmp_path):
    output = tmp_path / "missing.jpg"

    completed = _run_cli(
        "image-convert",
        str(tmp_path / "missing.png"),
        "--output",
        str(output),
        "--format",
        "JPG",
        "--json",
    )

    assert completed.returncode == 1
    result = json.loads(completed.stdout)
    assert result["status"] == "failed"
    assert result["outputs"] == []
    assert not output.exists()


def test_cli_image_convert_publishes_image(tmp_path):
    source = tmp_path / "source.png"
    output = tmp_path / "converted.jpg"
    Image.new("RGB", (8, 8), "red").save(source)

    completed = _run_cli(
        "image-convert",
        str(source),
        "--output",
        str(output),
        "--format",
        "JPG",
        "--json",
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["outputs"] == [str(output)]
    assert Image.open(output).format == "JPEG"


def test_cli_image_colors_returns_color_data(tmp_path):
    source = tmp_path / "source.png"
    Image.new("RGB", (32, 32), (255, 0, 0)).save(source)

    completed = _run_cli("image-colors", str(source), "--count", "3", "--json")

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.isascii()
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["outputs"] == []
    colors = result["data"]["colors"]
    assert colors and colors[0]["hex"] == "#ff0000"


def test_cli_image_colors_reports_failure_for_missing_input(tmp_path):
    completed = _run_cli(
        "image-colors", str(tmp_path / "missing.png"), "--json"
    )

    assert completed.returncode == 1
    result = json.loads(completed.stdout)
    assert result["status"] == "failed"
    assert "data" not in result


def test_cli_image_vectorize_publishes_svg(tmp_path):
    source = tmp_path / "source.png"
    output = tmp_path / "out.svg"
    Image.new("RGB", (40, 40), (0, 128, 255)).save(source)

    completed = _run_cli(
        "image-vectorize", str(source), "--output", str(output), "--json"
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["outputs"] == [str(output)]
    assert "<svg" in output.read_text(encoding="utf-8")[:400]


def test_cli_image_to_pdf_merges_and_reports_output(tmp_path):
    first = tmp_path / "a.png"
    second = tmp_path / "b.png"
    output = tmp_path / "merged.pdf"
    Image.new("RGB", (24, 24), "red").save(first)
    Image.new("RGB", (24, 24), "blue").save(second)

    completed = _run_cli(
        "image-to-pdf", str(first), str(second), "--output", str(output), "--json"
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["outputs"] == [str(output)]
    assert len(PdfReader(str(output)).pages) == 2


def test_cli_image_to_pdf_single_mode_reports_each_output(tmp_path):
    first = tmp_path / "a.png"
    second = tmp_path / "b.png"
    output_dir = tmp_path / "singles"
    Image.new("RGB", (24, 24), "red").save(first)
    Image.new("RGB", (24, 24), "blue").save(second)

    completed = _run_cli(
        "image-to-pdf",
        str(first),
        str(second),
        "--output",
        str(output_dir),
        "--single",
        "--json",
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["succeeded"] == 2
    assert sorted(result["outputs"]) == sorted(
        str(path) for path in output_dir.glob("*.pdf")
    )


def test_cli_text_extract_code_writes_merged_file(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (source / "a.py").write_text("print('a')", encoding="utf-8")
    (source / "b.py").write_text("print('b')", encoding="utf-8")
    output = tmp_path / "all.txt"

    completed = _run_cli(
        "text-extract-code",
        str(source),
        "--extensions",
        ".py",
        "--output",
        str(output),
        "--json",
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["outputs"] == [str(output)]
    content = output.read_text(encoding="utf-8")
    assert "print('a')" in content and "print('b')" in content


def test_cli_text_extract_code_rejects_output_that_is_an_input(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    target = source / "a.py"
    target.write_text("keep me", encoding="utf-8")

    completed = _run_cli(
        "text-extract-code",
        str(source),
        "--extensions",
        ".py",
        "--output",
        str(target),
        "--json",
    )

    assert completed.returncode == 1
    assert json.loads(completed.stdout)["status"] == "failed"
    assert target.read_text(encoding="utf-8") == "keep me"


def test_cli_text_txt_to_pdf_converts_file(tmp_path):
    source = tmp_path / "note.txt"
    source.write_text("hello world", encoding="utf-8")

    completed = _run_cli("text-txt-to-pdf", str(source), "--json")

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["succeeded"] == 1
    assert result["outputs"] == [str(tmp_path / "note.pdf")]
    assert (tmp_path / "note.pdf").is_file()


def test_cli_files_rename_preview_returns_plan_data(tmp_path):
    first = tmp_path / "a.png"
    second = tmp_path / "b.png"
    Image.new("RGB", (8, 8), "red").save(first)
    Image.new("RGB", (8, 8), "blue").save(second)

    completed = _run_cli(
        "files-rename-preview",
        str(first),
        str(second),
        "--template",
        "{index3}_{name}.{ext}",
        "--json",
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["outputs"] == []
    plan = result["data"]["plan"]
    assert [item["new_name"] for item in plan] == ["001_a.png", "002_b.png"]


def test_cli_files_rename_preview_reports_conflicts_as_failure(tmp_path):
    source = tmp_path / "a.png"
    Image.new("RGB", (8, 8), "red").save(source)

    completed = _run_cli(
        "files-rename-preview",
        str(source),
        "--template",
        "{name}.{ext}",
        "--json",
    )

    assert completed.returncode == 1
    result = json.loads(completed.stdout)
    assert result["status"] == "failed"
    assert result["data"]["plan"][0]["conflict"] is True

def _require_ghostscript():
    pytest.importorskip("pytest")
    from core.external_tools.manager import ExternalToolManager

    tool = ExternalToolManager().get_tool("ghostscript")
    path = tool.get_path() if tool and not tool.is_disabled else None
    if not path:
        pytest.skip("Ghostscript 未安装")
    return path


def test_cli_pdf_compress_publishes_smaller_file(tmp_path):
    _require_ghostscript()
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 2)

    completed = _run_cli("pdf-compress", str(source), "--quality", "/screen", "--json")

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["succeeded"] == 1
    output = Path(result["outputs"][0])
    assert output.is_file()
    assert output.name == "doc_compressed.pdf"
    assert len(PdfReader(str(output)).pages) == 2


def test_cli_pdf_compress_reports_missing_ghostscript(monkeypatch, tmp_path):
    import app.cli as cli

    monkeypatch.setattr(cli, "_ghostscript_path", lambda: None)
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 1)

    result = cli._execute(
        cli.build_parser().parse_args(
            ["pdf-compress", str(source), "--json"]
        ),
        lambda: False,
    )

    assert result.status.value == "failed"
    assert "Ghostscript" in result.message
    assert result.outputs == ()


def test_cli_pdf_render_writes_pages(tmp_path):
    source = tmp_path / "doc.pdf"
    output_dir = tmp_path / "pages"
    _make_pdf(source, 2)

    completed = _run_cli(
        "pdf-render", str(source), "--output", str(output_dir), "--dpi", "72", "--json"
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert len(result["outputs"]) == 2
    assert all(Path(path).is_file() for path in result["outputs"])


def test_cli_pdf_render_honours_page_range(tmp_path):
    source = tmp_path / "doc.pdf"
    output_dir = tmp_path / "pages"
    _make_pdf(source, 3)

    completed = _run_cli(
        "pdf-render",
        str(source),
        "--output",
        str(output_dir),
        "--dpi",
        "72",
        "--first-page",
        "2",
        "--last-page",
        "2",
        "--json",
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert len(result["outputs"]) == 1
    assert result["outputs"][0].endswith("page_0002.png")


def test_cli_pdf_render_reports_invalid_page_range(tmp_path):
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 2)

    completed = _run_cli(
        "pdf-render",
        str(source),
        "--output",
        str(tmp_path / "pages"),
        "--first-page",
        "2",
        "--last-page",
        "1",
        "--json",
    )

    assert completed.returncode == 1
    result = json.loads(completed.stdout)
    assert result["status"] == "failed"
    assert "页码范围无效" in result["message"]


def test_cli_markdown_html_round_trip(tmp_path):
    source = tmp_path / "note.md"
    source.write_text("# Title\n\nSome **bold** text.\n", encoding="utf-8")
    html_dir = tmp_path / "html"
    md_dir = tmp_path / "md"

    first = _run_cli(
        "text-markdown-html",
        str(source),
        "--direction",
        "md-to-html",
        "--output-dir",
        str(html_dir),
        "--json",
    )
    assert first.returncode == 0, first.stderr
    html_path = Path(json.loads(first.stdout)["outputs"][0])
    assert html_path.is_file()
    assert "<h1" in html_path.read_text(encoding="utf-8")

    second = _run_cli(
        "text-markdown-html",
        str(html_path),
        "--direction",
        "html-to-md",
        "--output-dir",
        str(md_dir),
        "--json",
    )
    assert second.returncode == 0, second.stderr
    md_path = Path(json.loads(second.stdout)["outputs"][0])
    assert md_path.is_file()
    assert "Title" in md_path.read_text(encoding="utf-8")


def test_cli_markdown_html_creates_missing_output_dir(tmp_path):
    source = tmp_path / "note.md"
    source.write_text("# T\n", encoding="utf-8")
    output_dir = tmp_path / "nested" / "deep"

    completed = _run_cli(
        "text-markdown-html",
        str(source),
        "--direction",
        "md-to-html",
        "--output-dir",
        str(output_dir),
        "--json",
    )

    assert completed.returncode == 0, completed.stderr
    assert output_dir.is_dir()
    assert Path(json.loads(completed.stdout)["outputs"][0]).is_file()


def test_cli_markdown_batch_pdf_reports_missing_pdf_engine(tmp_path):
    source = tmp_path / "note.md"
    source.write_text("# T\n", encoding="utf-8")

    completed = _run_cli(
        "text-markdown-batch-pdf",
        str(source),
        "--pdf-engine",
        "definitely-not-a-real-engine",
        "--json",
    )

    assert completed.returncode == 1
    result = json.loads(completed.stdout)
    assert result["status"] == "failed"
    assert "definitely-not-a-real-engine" in result["message"]


def test_cli_markdown_batch_pdf_fails_when_pandoc_absent(monkeypatch, tmp_path):
    import app.cli as cli
    from core.features.text import markdown_pdf_pandoc

    monkeypatch.setattr(
        markdown_pdf_pandoc.PandocMarkdownToPdf,
        "is_available",
        lambda self: False,
    )
    source = tmp_path / "note.md"
    source.write_text("# T\n", encoding="utf-8")

    result = cli._execute(
        cli.build_parser().parse_args(
            ["text-markdown-batch-pdf", str(source), "--json"]
        ),
        lambda: False,
    )

    assert result.status.value == "failed"
    assert "Pandoc" in result.message


def test_cli_libreoffice_convert_reports_missing_tool(monkeypatch, tmp_path):
    import app.cli as cli
    from core.features.office import libreoffice_converter

    monkeypatch.setattr(
        libreoffice_converter.LibreOfficeFormatConverter,
        "is_available",
        lambda self: False,
    )
    source = tmp_path / "doc.docx"
    source.write_bytes(b"not really docx")

    result = cli._execute(
        cli.build_parser().parse_args(
            ["office-libreoffice-convert", str(source), "--to", "pdf", "--json"]
        ),
        lambda: False,
    )

    assert result.status.value == "failed"
    assert "LibreOffice" in result.message


def test_cli_word_markdown_reports_missing_pandoc(monkeypatch, tmp_path):
    import app.cli as cli
    from core.features.office import word_converter

    monkeypatch.setattr(
        word_converter.WordConverter, "is_pandoc_available", lambda self: False
    )
    source = tmp_path / "note.md"
    source.write_text("# T\n", encoding="utf-8")

    result = cli._execute(
        cli.build_parser().parse_args(
            ["office-word-markdown", str(source), "--direction", "md-to-docx", "--json"]
        ),
        lambda: False,
    )

    assert result.status.value == "failed"
    assert "Pandoc" in result.message


def _make_pdf_with_images(path, pages=2):
    with Image.new("RGB", (32, 32), "red") as image:
        image.save(path, "PDF")


def test_pdf_renderer_uses_ghostscript_when_pymupdf_missing(monkeypatch, tmp_path):
    from core.features.pdf import pdf_page_renderer

    _require_ghostscript()
    monkeypatch.setattr(pdf_page_renderer, "PYMUPDF_AVAILABLE", False)
    monkeypatch.setattr(pdf_page_renderer, "pymupdf", None)

    source = tmp_path / "doc.pdf"
    _make_pdf(source, 3)
    output_dir = tmp_path / "out"
    renderer = pdf_page_renderer.PDFPageRenderer()
    result = {}

    renderer.render_all(
        [str(source)],
        str(output_dir),
        dpi=72,
        use_ghostscript=True,
        on_finished=lambda ok, fail: result.update(ok=ok, fail=fail),
    )

    assert result == {"ok": 1, "fail": 0}
    assert len(list((output_dir / "doc_pages").glob("*.png"))) == 3


def test_ghostscript_page_count_handles_windows_path(monkeypatch, tmp_path):
    from core.features.pdf import pdf_page_renderer

    _require_ghostscript()
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 4)

    renderer = pdf_page_renderer.PDFPageRenderer()
    assert renderer._count_pages_with_ghostscript(str(source)) == 4


def test_page_count_fallback_handles_special_chars_without_subprocess(monkeypatch, tmp_path):
    import os
    from core.features.pdf import pdf_page_renderer

    def fail_if_subprocess_run(*args, **kwargs):
        cmd = args[0] if args else kwargs.get("args", [])
        assert "-dNOSAFER" not in cmd
        raise AssertionError("page counting must not invoke subprocess.run")

    monkeypatch.setattr(pdf_page_renderer.subprocess, "run", fail_if_subprocess_run)

    renderer = pdf_page_renderer.PDFPageRenderer()

    sub = tmp_path / "dir (1)"
    sub.mkdir()
    tricky_pdf = sub / "doc) pop (99999) (.pdf"
    _make_pdf(tricky_pdf, 3)
    assert renderer._count_pages_with_ghostscript(str(tricky_pdf)) == 3

    if os.name != "nt":
        backslash_pdf = tmp_path / r"bad\name) (1).pdf"
        _make_pdf(backslash_pdf, 2)
        assert renderer._count_pages_with_ghostscript(str(backslash_pdf)) == 2

    injected_dummy = tmp_path / "doc) pop (99999) print flush quit (.pdf"
    injected_dummy.write_bytes(b"not a valid pdf")
    assert renderer._count_pages_with_ghostscript(str(injected_dummy)) == 0

    missing_win_path = r"C:\nonexistent\doc) pop (99999) (.pdf"
    assert renderer._count_pages_with_ghostscript(missing_win_path) == 0


def test_page_count_fallback_returns_zero_for_encrypted_and_invalid_pdf(monkeypatch, tmp_path):
    from core.features.pdf import pdf_page_renderer

    monkeypatch.setattr(
        pdf_page_renderer.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("page counting must not invoke subprocess.run")
        ),
    )

    encrypted = tmp_path / "encrypted.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.encrypt("secret")
    with encrypted.open("wb") as stream:
        writer.write(stream)

    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"%PDF-1.4\ncorrupted")

    renderer = pdf_page_renderer.PDFPageRenderer()
    assert renderer._count_pages_with_ghostscript(str(encrypted)) == 0
    assert renderer._count_pages_with_ghostscript(str(corrupt)) == 0

    monkeypatch.setattr(pdf_page_renderer, "PYMUPDF_AVAILABLE", False)
    monkeypatch.setattr(pdf_page_renderer, "pymupdf", None)
    monkeypatch.setattr(renderer, "is_gs_available", lambda: True)

    result = {}
    renderer.render_all(
        [str(encrypted), str(corrupt)],
        str(tmp_path / "out"),
        dpi=72,
        use_ghostscript=True,
        on_finished=lambda ok, fail: result.update(ok=ok, fail=fail),
    )
    assert result == {"ok": 0, "fail": 2}


def test_cli_pdf_render_auto_falls_back_when_pymupdf_missing(monkeypatch, tmp_path):
    from core.features.pdf import pdf_page_renderer

    _require_ghostscript()
    monkeypatch.setattr(pdf_page_renderer, "PYMUPDF_AVAILABLE", False)
    monkeypatch.setattr(pdf_page_renderer, "pymupdf", None)
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 2)

    import app.cli as cli

    result = cli._execute(
        cli.build_parser().parse_args(
            [
                "pdf-render",
                str(source),
                "-o",
                str(tmp_path / "out"),
                "--dpi",
                "72",
                "--json",
            ]
        ),
        lambda: False,
    )

    assert result.status.value == "success"
    assert len(result.outputs) == 2


def test_cli_pdf_render_auto_reports_when_no_engine(monkeypatch, tmp_path):
    from core.features.pdf import pdf_page_renderer

    monkeypatch.setattr(pdf_page_renderer, "PYMUPDF_AVAILABLE", False)
    monkeypatch.setattr(pdf_page_renderer, "pymupdf", None)
    monkeypatch.setattr(
        pdf_page_renderer.PDFPageRenderer, "is_gs_available", lambda self: False
    )
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 1)

    import app.cli as cli

    result = cli._execute(
        cli.build_parser().parse_args(
            ["pdf-render", str(source), "-o", str(tmp_path / "out"), "--dpi", "72"]
        ),
        lambda: False,
    )

    assert result.status.value == "failed"
    assert "渲染引擎" in result.message


def _require_office():
    import comtypes.client

    try:
        app = comtypes.client.CreateObject("Word.Application", dynamic=True)
    except Exception:
        pytest.skip("未安装 Microsoft Office")
    try:
        app.Quit()
    except Exception:
        pass


def _make_docx(path):
    import docx

    document = docx.Document()
    document.add_paragraph("cli office smoke")
    document.save(path)


def _make_xlsx(path):
    import openpyxl

    workbook = openpyxl.Workbook()
    workbook.active["A1"] = "cli"
    workbook.save(path)


def _make_pptx(path, slides=2):
    from pptx import Presentation

    presentation = Presentation()
    for _ in range(slides):
        presentation.slides.add_slide(presentation.slide_layouts[1])
    presentation.save(path)


def test_cli_office_word_to_pdf(tmp_path):
    _require_office()
    source = tmp_path / "a.docx"
    _make_docx(source)

    completed = _run_cli("office-word-to-pdf", str(source), "--json")

    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["outputs"] == [str(source.with_suffix(".pdf"))]
    assert result["data"]["backend"] == "Microsoft Word"
    assert source.with_suffix(".pdf").is_file()


def test_cli_office_excel_to_pdf(tmp_path):
    _require_office()
    source = tmp_path / "b.xlsx"
    _make_xlsx(source)

    completed = _run_cli("office-excel-to-pdf", str(source), "--json")

    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["data"]["backend"] == "Microsoft Excel"
    assert source.with_suffix(".pdf").is_file()


def test_cli_office_ppt_to_pdf(tmp_path):
    _require_office()
    source = tmp_path / "deck.pptx"
    _make_pptx(source)

    completed = _run_cli("office-ppt-to-pdf", str(source), "--json")

    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["data"]["backend"] == "Microsoft PowerPoint"
    assert source.with_suffix(".pdf").is_file()


def test_cli_office_ppt_to_images(tmp_path):
    _require_office()
    source = tmp_path / "deck.pptx"
    output_dir = tmp_path / "imgs"
    _make_pptx(source, slides=2)

    completed = _run_cli(
        "office-ppt-to-images", str(source), "--output-dir", str(output_dir), "--json"
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert len(result["outputs"]) == 2
    assert all(Path(path).is_file() for path in result["outputs"])


def test_cli_office_doc_to_docx(tmp_path):
    _require_office()
    import comtypes.client

    source = tmp_path / "a.docx"
    _make_docx(source)
    legacy = tmp_path / "legacy.doc"

    comtypes.CoInitialize()
    word = comtypes.client.CreateObject("Word.Application", dynamic=True)
    try:
        word.Visible = False
        document = word.Documents.Open(str(source), False, True, False)
        document.SaveAs2(str(legacy), 0)
        document.Close(0)
    finally:
        word.Quit()
        comtypes.CoUninitialize()

    output_dir = tmp_path / "out"
    completed = _run_cli(
        "office-doc-to-docx", str(legacy), "--output-dir", str(output_dir), "--json"
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "success"
    assert result["outputs"] == [str(output_dir / "legacy.docx")]
    assert (output_dir / "legacy.docx").is_file()


def test_cli_office_to_pdf_reports_failure_when_no_backend(monkeypatch, tmp_path):
    import app.cli as cli
    from core.engines.office import word as word_module

    def boom(self):
        raise OSError("no office")

    monkeypatch.setattr(word_module.WordEngine, "_create_app", boom)
    source = tmp_path / "a.docx"
    source.write_bytes(b"not a real docx")

    result = cli._execute(
        cli.build_parser().parse_args(
            [
                "office-word-to-pdf",
                str(source),
                "--no-libreoffice-fallback",
                "--json",
            ]
        ),
        lambda: False,
    )

    assert result.status.value == "failed"
    assert result.succeeded == 0


def test_cli_office_to_pdf_falls_back_to_libreoffice(monkeypatch, tmp_path):
    import app.cli as cli
    from core.engines.office import libreoffice as lo_module
    from core.engines.office import word as word_module

    def boom(self):
        raise OSError("no office")

    monkeypatch.setattr(word_module.WordEngine, "_create_app", boom)
    monkeypatch.setattr(
        lo_module.LibreOfficeEngine, "convert", lambda self, paths: (1, 0)
    )
    source = tmp_path / "a.docx"
    source.write_bytes(b"not a real docx")

    result = cli._execute(
        cli.build_parser().parse_args(["office-word-to-pdf", str(source), "--json"]),
        lambda: False,
    )

    assert result.data["backend"] == "LibreOffice"
    assert result.succeeded == 1


def test_cli_office_keeps_success_when_cancel_arrives_after_last_file(
    monkeypatch, tmp_path
):
    import app.cli as cli
    from core.engines.office import libreoffice as lo_module
    from core.engines.office import word as word_module

    def boom(self):
        raise OSError("no office")

    monkeypatch.setattr(word_module.WordEngine, "_create_app", boom)
    monkeypatch.setattr(
        lo_module.LibreOfficeEngine, "convert", lambda self, paths: (1, 0)
    )
    source = tmp_path / "a.docx"
    source.write_bytes(b"not a real docx")

    result = cli._execute(
        cli.build_parser().parse_args(["office-word-to-pdf", str(source), "--json"]),
        lambda: True,
    )

    assert result.status.value == "success"
    assert result.succeeded == 1


def test_cli_office_reports_cancelled_when_interrupted(monkeypatch, tmp_path):
    import app.cli as cli
    from core.engines.office import libreoffice as lo_module
    from core.engines.office import word as word_module

    def boom(self):
        raise OSError("no office")

    monkeypatch.setattr(word_module.WordEngine, "_create_app", boom)
    # 两个输入只完成一个：留下未处理的文件，才是真正的中途中断
    monkeypatch.setattr(
        lo_module.LibreOfficeEngine, "convert", lambda self, paths: (1, 0)
    )
    sources = [tmp_path / name for name in ("a.docx", "b.docx")]
    for source in sources:
        source.write_bytes(b"not a real docx")

    result = cli._execute(
        cli.build_parser().parse_args(
            ["office-word-to-pdf", *(str(p) for p in sources), "--json"]
        ),
        lambda: True,
    )

    assert result.status.value == "cancelled"


import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _make_png(path, size=(1200, 1200)):
    from PIL import Image

    Image.new("RGB", size, (40, 70, 100)).save(path)


def _run_watermark(tmp_path, *extra):
    from app.cli import _execute, build_parser

    source = tmp_path / "shot.png"
    _make_png(source)
    args = build_parser().parse_args(
        ["image-remove-watermark", str(source), *extra, "--json"]
    )
    return _execute(args, lambda: False), source


def test_cli_remove_watermark_writes_beside_source(tmp_path):
    result, source = _run_watermark(tmp_path)

    expected = source.with_name("shot_clean.png")
    assert result.status.value == "success"
    assert result.outputs == (str(expected),)
    assert expected.is_file()


def test_cli_remove_watermark_honours_output_dir(tmp_path):
    target_dir = tmp_path / "out"
    result, _ = _run_watermark(tmp_path, "-o", str(target_dir))

    expected = target_dir / "shot_clean.png"
    assert result.status.value == "success"
    assert result.outputs == (str(expected),)
    assert expected.is_file()


def test_cli_remove_watermark_reports_missing_input(tmp_path):
    from app.cli import _execute, build_parser

    missing = tmp_path / "nope.png"
    args = build_parser().parse_args(
        ["image-remove-watermark", str(missing), "--json"]
    )

    result = _execute(args, lambda: False)

    assert result.status.value == "failed"
    assert result.failed == 1


def test_cli_remove_watermark_processes_every_file(tmp_path):
    from app.cli import _execute, build_parser
    from PIL import Image

    sources = []
    for name in ("a.png", "b.png"):
        path = tmp_path / name
        Image.new("RGB", (600, 600), (20, 40, 60)).save(path)
        sources.append(str(path))

    args = build_parser().parse_args(
        ["image-remove-watermark", *sources, "--json"]
    )
    result = _execute(args, lambda: False)

    assert result.status.value == "success"
    assert result.succeeded == 2
    assert len(result.outputs) == 2


def test_cli_remove_watermark_is_interruptible():
    import app.cli as cli

    assert "image-remove-watermark" in cli.INTERRUPTIBLE


def test_cli_remove_watermark_preserves_input_order(tmp_path):
    from app.cli import _execute, build_parser
    from PIL import Image

    names = ("z.png", "a.png", "m.png", "b.png")
    sources = []
    for name in names:
        path = tmp_path / name
        Image.new("RGB", (200, 200), (30, 50, 70)).save(path)
        sources.append(str(path))

    out_dir = tmp_path / "out"
    args = build_parser().parse_args(
        ["image-remove-watermark", *sources, "-o", str(out_dir), "--json"]
    )
    result = _execute(args, lambda: False)

    expected = tuple(str(out_dir / f"{Path(name).stem}_clean.png") for name in names)
    assert result.status.value == "success"
    assert result.succeeded == 4
    assert result.failed == 0
    assert result.outputs == expected


def test_cli_remove_watermark_missing_input_includes_error_hint(tmp_path):
    from app.cli import _execute, build_parser

    missing = tmp_path / "nope.png"
    args = build_parser().parse_args(
        ["image-remove-watermark", str(missing), "--json"]
    )
    result = _execute(args, lambda: False)

    assert result.status.value == "failed"
    assert result.succeeded == 0
    assert result.failed == 1
    assert "Failed" in result.message
    assert "nope.png" in result.message


def test_cli_remove_watermark_partial_failure_preserves_outputs_and_hint(tmp_path):
    from app.cli import _execute, build_parser
    from PIL import Image

    valid1 = tmp_path / "first.png"
    valid2 = tmp_path / "second.png"
    missing = tmp_path / "missing.png"
    Image.new("RGB", (200, 200), (20, 40, 60)).save(valid1)
    Image.new("RGB", (200, 200), (40, 60, 80)).save(valid2)

    out_dir = tmp_path / "out"
    args = build_parser().parse_args(
        [
            "image-remove-watermark",
            str(valid1),
            str(missing),
            str(valid2),
            "-o",
            str(out_dir),
            "--json",
        ]
    )
    result = _execute(args, lambda: False)

    assert result.status.value == "failed"
    assert result.succeeded == 2
    assert result.failed == 1
    assert result.outputs == (
        str(out_dir / "first_clean.png"),
        str(out_dir / "second_clean.png"),
    )
    assert "Failed" in result.message
    assert "missing.png" in result.message


def test_cli_remove_watermark_cancelled_before_start(tmp_path):
    from app.cli import _execute, build_parser

    source = tmp_path / "shot.png"
    _make_png(source, size=(200, 200))
    args = build_parser().parse_args(
        ["image-remove-watermark", str(source), "--json"]
    )

    result = _execute(args, lambda: True)

    assert result.status.value == "cancelled"
    assert result.succeeded == 0
    assert result.outputs == ()
    assert not source.with_name("shot_clean.png").exists()


def test_cli_remove_watermark_cancelled_mid_batch(tmp_path, monkeypatch):
    import threading
    import time
    from app.cli import _execute, build_parser
    from core.features.image.gemini_watermark_remover import GeminiWatermarkRemover

    sources = []
    for idx in range(6):
        p = tmp_path / f"img_{idx}.png"
        _make_png(p, size=(200, 200))
        sources.append(str(p))

    cancel_event = threading.Event()
    orig_process_image = GeminiWatermarkRemover.process_image

    def cancelling_process_image(self, input_path, output_path=None, **kwargs):
        time.sleep(0.04)
        ok = orig_process_image(self, input_path, output_path, **kwargs)
        cancel_event.set()
        return ok

    monkeypatch.setattr(GeminiWatermarkRemover, "process_image", cancelling_process_image)

    args = build_parser().parse_args(
        ["image-remove-watermark", *sources, "-o", str(tmp_path / "out"), "--json"]
    )
    result = _execute(args, cancel_event.is_set)

    assert result.status.value == "cancelled"
    assert 1 <= result.succeeded < len(sources)
    assert len(result.outputs) == result.succeeded


def test_cli_remove_watermark_keeps_success_on_late_cancel(tmp_path, monkeypatch):
    from app.cli import _execute, build_parser
    from core.features.image.gemini_watermark_remover import GeminiWatermarkRemover

    source = tmp_path / "shot.png"
    _make_png(source, size=(200, 200))
    cancelled = False
    orig_process_batch = GeminiWatermarkRemover.process_batch

    def finish_then_cancel(self, files, output_dir=None, **kwargs):
        nonlocal cancelled
        res = orig_process_batch(self, files, output_dir=output_dir, **kwargs)
        cancelled = True
        return res

    monkeypatch.setattr(GeminiWatermarkRemover, "process_batch", finish_then_cancel)

    args = build_parser().parse_args(
        ["image-remove-watermark", str(source), "--json"]
    )
    result = _execute(args, lambda: cancelled)

    assert result.status.value == "success"
    assert result.succeeded == 1
    assert result.outputs == (str(source.with_name("shot_clean.png")),)


def test_cli_markdown_to_pdf_builtin_writes_single_page(tmp_path):
    from app.cli import _execute, build_parser
    from pypdf import PdfReader

    source = tmp_path / "note.md"
    source.write_text("# Title\n\nHello world.\n", encoding="utf-8")
    args = build_parser().parse_args(
        ["text-markdown-to-pdf", str(source), "--engine", "builtin", "--json"]
    )

    result = _execute(args, lambda: False)

    expected = tmp_path / "note.pdf"
    assert result.status.value == "success"
    assert result.outputs == (str(expected),)
    assert result.data["engine"] == "builtin"
    reader = PdfReader(str(expected))
    assert len(reader.pages) == 1
    assert "Hello world" in reader.pages[0].extract_text()


def test_cli_markdown_to_pdf_reports_pandoc_requirement(tmp_path):
    from app.cli import _execute, build_parser

    source = tmp_path / "note.md"
    source.write_text("text\n", encoding="utf-8")
    args = build_parser().parse_args(
        ["text-markdown-to-pdf", str(source), "--engine", "pandoc", "--json"]
    )

    result = _execute(args, lambda: False)

    if result.status.value == "failed":
        assert "Pandoc" in result.message
    else:
        assert result.data["engine"] == "pandoc"


def test_cli_markdown_to_pdf_honours_output_dir(tmp_path):
    from app.cli import _execute, build_parser

    source = tmp_path / "note.md"
    source.write_text("body\n", encoding="utf-8")
    target_dir = tmp_path / "pdf"
    args = build_parser().parse_args(
        [
            "text-markdown-to-pdf",
            str(source),
            "-o",
            str(target_dir),
            "--engine",
            "builtin",
            "--json",
        ]
    )

    result = _execute(args, lambda: False)

    expected = target_dir / "note.pdf"
    assert result.status.value == "success"
    assert result.outputs == (str(expected),)
    assert expected.is_file()


def test_cli_markdown_to_pdf_json_is_ascii(tmp_path):
    import subprocess
    import sys

    source = tmp_path / "note.md"
    source.write_text("body\n", encoding="utf-8")
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.cli",
            "text-markdown-to-pdf",
            str(source),
            "--engine",
            "builtin",
            "--json",
        ],
        capture_output=True,
        encoding="utf-8",
        cwd=ROOT,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip().isascii()
    assert json.loads(completed.stdout)["status"] == "success"


def test_cli_markdown_to_pdf_pandoc_batch_probes_o1(tmp_path, monkeypatch):
    import shutil
    import types
    from app.cli import _execute, build_parser
    from core.plugins import PluginManager
    from core.plugins.pandoc_plugin import PandocPlugin

    class _CountingTool:
        name = "pandoc"

        def __init__(self):
            self.is_available_calls = 0
            self.get_executable_path_calls = 0

        def is_available(self) -> bool:
            self.is_available_calls += 1
            return True

        def get_executable_path(self) -> str:
            self.get_executable_path_calls += 1
            return "/fake/pandoc"

        def get_version(self) -> str:
            return "3.1.0"

    tool = _CountingTool()

    class _FakeToolManager:
        def get_tool(self, name: str):
            return tool if name == "pandoc" else None

    class _FakeAppContainer:
        external_tool_manager = _FakeToolManager()

    fake_container_mod = types.ModuleType("app.container")
    fake_container_mod.AppContainer = _FakeAppContainer
    monkeypatch.setitem(sys.modules, "app.container", fake_container_mod)

    which_calls: list[str] = []
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: (which_calls.append(name), "/usr/bin/xelatex" if name == "xelatex" else None)[1],
    )

    helper = tmp_path / "fake_pandoc_cli.py"
    helper.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "data = sys.stdin.read()\n"
        "out_path = Path(args[args.index('-o') + 1])\n"
        "out_path.write_text('PDF:' + data.strip(), encoding='utf-8')\n",
        encoding="utf-8",
    )
    orig_popen = subprocess.Popen

    def _redirect_popen(cmd, *args, **kwargs):
        return orig_popen([sys.executable, str(helper), *cmd[1:]], *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", _redirect_popen)

    # 隔离 PluginManager，仅注册一个全新的 PandocPlugin
    fresh_plugin = PandocPlugin()
    monkeypatch.setattr(
        PluginManager,
        "get_preferred_plugin",
        lambda self, cap, config=None: fresh_plugin if (cap == "markdown_to_pdf" and fresh_plugin.is_available) else None,
    )

    sources = []
    for i in range(16):
        src = tmp_path / f"doc_{i:02d}.md"
        src.write_text(f"# Doc {i}\n", encoding="utf-8")
        sources.append(str(src))

    out_dir = tmp_path / "pdf_out"
    args = build_parser().parse_args(
        ["text-markdown-to-pdf", *sources, "-o", str(out_dir), "--engine", "pandoc", "--json"]
    )
    result = _execute(args, lambda: False)

    assert result.status.value == "success"
    assert result.succeeded == 16
    assert result.failed == 0
    assert result.data == {"engine": "pandoc"}
    assert result.outputs == tuple(str(out_dir / f"doc_{i:02d}.pdf") for i in range(16))
    assert tool.is_available_calls == 1, f"tool.is_available 应仅调用 1 次，实际 {tool.is_available_calls}"
    assert tool.get_executable_path_calls == 1, f"tool.get_executable_path 应仅调用 1 次，实际 {tool.get_executable_path_calls}"
    assert which_calls == ["xelatex"], f"shutil.which 应仅探测 1 次，实际 {which_calls}"


def test_cli_markdown_to_pdf_required_pandoc_unavailable_single_probe_fails_fast(tmp_path, monkeypatch):
    import shutil
    import types
    from app.cli import _execute, build_parser
    from core.plugins import PluginManager
    from core.plugins.pandoc_plugin import PandocPlugin

    class _CountingTool:
        name = "pandoc"

        def __init__(self):
            self.is_available_calls = 0

        def is_available(self) -> bool:
            self.is_available_calls += 1
            return True

        def get_executable_path(self) -> str:
            return "/fake/pandoc"

        def get_version(self) -> str:
            return "3.1.0"

    tool = _CountingTool()

    class _FakeToolManager:
        def get_tool(self, name: str):
            return tool if name == "pandoc" else None

    class _FakeAppContainer:
        external_tool_manager = _FakeToolManager()

    fake_container_mod = types.ModuleType("app.container")
    fake_container_mod.AppContainer = _FakeAppContainer
    monkeypatch.setitem(sys.modules, "app.container", fake_container_mod)

    which_calls: list[str] = []
    monkeypatch.setattr(shutil, "which", lambda name: (which_calls.append(name), None)[1])

    fresh_plugin = PandocPlugin()
    monkeypatch.setattr(
        PluginManager,
        "get_preferred_plugin",
        lambda self, cap, config=None: fresh_plugin if (cap == "markdown_to_pdf" and fresh_plugin.is_available) else None,
    )

    sources = []
    for i in range(4):
        src = tmp_path / f"missing_{i}.md"
        src.write_text(f"# Missing {i}\n", encoding="utf-8")
        sources.append(str(src))

    args = build_parser().parse_args(
        ["text-markdown-to-pdf", *sources, "--engine", "pandoc", "--json"]
    )
    result = _execute(args, lambda: False)

    assert result.status.value == "failed"
    assert result.failed == 4
    assert "--engine builtin" in result.message
    assert tool.is_available_calls == 1
    assert which_calls == ["xelatex", "pdflatex", "wkhtmltopdf"]

