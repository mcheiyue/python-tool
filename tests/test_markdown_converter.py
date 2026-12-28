"""Markdown 转换链特征测试（蓝图 §4：纯文本输入，pandoc 缺席走纯 Python 分支）。

锁定 R6 改写后的 MarkdownConverter 回调契约与纯 Python 分支行为。
Pandoc 分支不在本测试范围（需真装 pandoc + LaTeX），由界面手工冒烟覆盖。
"""
import os
from types import SimpleNamespace

import pytest

from core.features.text.html_sanitizer import sanitize_markdown_html
from core.features.text.markdown_converter import MarkdownConverter


class _FakePandocTool:
    """pandoc 缺席替身，强制走纯 Python 分支"""

    def check_installed(self):
        return False

    def get_path(self):
        return None


@pytest.fixture
def converter(monkeypatch):
    c = MarkdownConverter()
    c.pandoc_tool = _FakePandocTool()
    return c


def _run(callable_, **kwargs):
    events = {"logs": [], "finished": []}
    callable_(
        on_log=events["logs"].append,
        on_finished=lambda ok, fail: events["finished"].append((ok, fail)),
        **kwargs,
    )
    return events


def test_md_to_html_basic(converter, tmp_path):
    src = tmp_path / "doc.md"
    src.write_text("# 标题\n\n正文 **粗体**\n\n```python\nprint(1)\n```\n", encoding="utf-8")

    events = _run(converter.convert_markdown_to_html, files=[str(src)], output_dir=str(tmp_path))

    out = tmp_path / "doc.html"
    assert out.exists()
    html = out.read_text(encoding="utf-8")
    assert "<h1" in html and "标题" in html
    assert "<strong>粗体</strong>" in html
    assert "<code" in html
    assert events["finished"] == [(1, 0)]


def test_html_to_md_basic(converter, tmp_path):
    src = tmp_path / "page.html"
    src.write_text("<h1>Title</h1><p>Hello <a href='http://x'>link</a></p>", encoding="utf-8")

    events = _run(converter.convert_html_to_markdown, files=[str(src)], output_dir=str(tmp_path))

    out = tmp_path / "page.md"
    assert out.exists()
    md = out.read_text(encoding="utf-8")
    assert "Title" in md and "link" in md
    assert events["finished"] == [(1, 0)]


def test_missing_input_counts_as_failure(converter, tmp_path):
    events = _run(
        converter.convert_markdown_to_html,
        files=[str(tmp_path / "nope.md")],
        output_dir=str(tmp_path),
    )

    assert events["finished"] == [(0, 1)]
    assert not (tmp_path / "nope.html").exists()


def test_stop_halts_batch(converter, tmp_path):
    files = []
    for i in range(3):
        p = tmp_path / f"f{i}.md"
        p.write_text(f"# doc {i}", encoding="utf-8")
        files.append(str(p))

    # 循环头检查 _is_running：progress 在检查之后触发，
    # 故在 curr==0 停止时仅处理完第 0 个文件，其余跳过
    events = {"finished": []}

    def on_progress(curr, total, msg):
        if curr == 0:
            converter.stop()

    converter.convert_markdown_to_html(
        files, str(tmp_path),
        on_progress=on_progress,
        on_finished=lambda ok, fail: events["finished"].append((ok, fail)),
    )

    assert events["finished"] == [(1, 0)]
    assert not (tmp_path / "f1.html").exists()


def test_log_and_progress_callbacks(converter, tmp_path):
    src = tmp_path / "x.md"
    src.write_text("# hi", encoding="utf-8")

    logs, progress = [], []
    converter.convert_markdown_to_html(
        [str(src)], str(tmp_path),
        on_log=logs.append,
        on_progress=lambda c, t, m: progress.append((c, t)),
    )

    assert any("成功" in m for m in logs)
    assert (0, 1) in progress and (1, 1) in progress


def test_sanitize_markdown_html_strips_xss_vectors():
    assert sanitize_markdown_html("") == ""

    raw_html = (
        '<script>alert("xss")</script>'
        '<iframe src="https://evil.example/embed"></iframe>'
        '<svg onload="alert(1)"><circle r="10"/></svg>'
        '<style>body { display: none; }</style>'
        '<img src="images/pic.png" onerror="alert(1)" alt="pic">'
        '<div data-html-injection-marker="inert-canary" onclick="alert(1)">正文</div>'
        '<a href="javascript:alert(1)">js-link</a>'
        '<a href="data:text/html,<script>alert(1)</script>">data-link</a>'
        '<a href="vbscript:msgbox(1)">vbs-link</a>'
        '<img src="javascript:alert(1)" alt="bad-img">'
    )
    cleaned = sanitize_markdown_html(raw_html)

    assert "<script" not in cleaned
    assert 'alert("xss")' not in cleaned
    assert "<iframe" not in cleaned
    assert "<svg" not in cleaned
    assert "<style" not in cleaned
    assert "onerror" not in cleaned
    assert "onload" not in cleaned
    assert "onclick" not in cleaned
    assert 'data-html-injection-marker="inert-canary"' not in cleaned
    assert "javascript:" not in cleaned
    assert "data:text/html" not in cleaned
    assert "vbscript:" not in cleaned

    assert 'src="images/pic.png"' in cleaned
    assert "<div>正文</div>" in cleaned
    assert ">js-link</a>" in cleaned


def test_md_to_html_sanitizes_raw_html_and_dangerous_schemes(converter, tmp_path):
    src = tmp_path / "untrusted.md"
    src.write_text(
        "# 安全测试\n\n"
        "<script>alert(1)</script>\n\n"
        '<iframe src="https://evil.example"></iframe>\n\n'
        '<svg onload="alert(1)"><circle r="5"/></svg>\n\n'
        '<img src="x" onerror="alert(1)">\n\n'
        '<div data-html-injection-marker="inert-canary" onclick="alert(1)">安全正文</div>\n\n'
        "[危险链接](javascript:alert(1))\n\n"
        "[数据链接](data:text/html,boom)\n",
        encoding="utf-8",
    )

    events = _run(converter.convert_markdown_to_html, files=[str(src)], output_dir=str(tmp_path))

    assert events["finished"] == [(1, 0)]
    out_html = (tmp_path / "untrusted.html").read_text(encoding="utf-8")
    assert "<script" not in out_html
    assert "<iframe" not in out_html
    assert "<svg" not in out_html
    assert "onerror" not in out_html
    assert "onload" not in out_html
    assert "onclick" not in out_html
    assert 'data-html-injection-marker="inert-canary"' not in out_html
    assert "javascript:" not in out_html
    assert "data:text/html" not in out_html
    assert "安全正文" in out_html


def test_md_to_html_preserves_standard_markdown_features(converter, tmp_path):
    src = tmp_path / "features.md"
    src.write_text(
        "# Section One\n\n"
        "**粗体** 与 *斜体*\n\n"
        "| 列A | 列B |\n"
        "| --- | --- |\n"
        "| 值1 | 值2 |\n\n"
        "[外链](https://example.com) / "
        "[邮箱](mailto:user@example.com) / "
        "[页内锚点](#section-one)\n\n"
        '![示意图](images/foo.png "图片说明")\n\n'
        "```python\n"
        "def greet(name):\n"
        "    return name\n"
        "```\n",
        encoding="utf-8",
    )

    events = _run(converter.convert_markdown_to_html, files=[str(src)], output_dir=str(tmp_path))

    assert events["finished"] == [(1, 0)]
    out_html = (tmp_path / "features.html").read_text(encoding="utf-8")
    assert '<h1 id="section-one">Section One</h1>' in out_html
    assert "<strong>粗体</strong>" in out_html
    assert "<em>斜体</em>" in out_html
    assert "<table>" in out_html and "<th>列A</th>" in out_html and "<td>值1</td>" in out_html
    assert 'href="https://example.com"' in out_html
    assert 'href="mailto:user@example.com"' in out_html
    assert 'href="#section-one"' in out_html
    assert 'src="images/foo.png"' in out_html
    assert 'alt="示意图"' in out_html
    assert 'title="图片说明"' in out_html
    assert 'class="codehilite"' in out_html
    assert "<span class=" in out_html


def test_md_to_html_escapes_title_filename(converter, tmp_path, monkeypatch):
    src = tmp_path / "note.md"
    out = tmp_path / "note.html"
    src.write_text("# 标题\n", encoding="utf-8")

    real_basename = os.path.basename

    def fake_basename(path):
        if str(path) == str(src):
            return 'note<title-marker>"quoted".md'
        return real_basename(path)

    monkeypatch.setattr("core.features.text.markdown_converter.os.path.basename", fake_basename)

    ok = converter._md_to_html_basic(str(src), str(out), include_css=True, log=lambda _m: None)
    assert ok is True
    out_html = out.read_text(encoding="utf-8")
    assert '<title>note<title-marker>"quoted".md</title>' not in out_html
    assert "<title>note&lt;title-marker&gt;&quot;quoted&quot;.md</title>" in out_html


@pytest.mark.skipif(os.name == "nt", reason="Windows 文件系统不允许文件名包含 < 或 >")
def test_md_to_html_escapes_angle_brackets_in_real_filename(converter, tmp_path):
    src = tmp_path / "note<title-marker>.md"
    src.write_text(
        '# 标题\n\n<div data-html-injection-marker="inert-canary">hello</div>\n',
        encoding="utf-8",
    )

    events = _run(converter.convert_markdown_to_html, files=[str(src)], output_dir=str(tmp_path))

    assert events["finished"] == [(1, 0)]
    out_html = (tmp_path / "note<title-marker>.html").read_text(encoding="utf-8")
    assert 'data-html-injection-marker="inert-canary"' not in out_html
    assert "<title>note<title-marker>.md</title>" not in out_html
    assert "<title>note&lt;title-marker&gt;.md</title>" in out_html


def test_markdown_interface_preview_and_light_export_sanitize_html(qtbot, tmp_path, monkeypatch):
    from ui.interfaces.text import markdown_interface as mi

    class _FakePluginManager:
        def get_preferred_plugin(self, _cap, _config):
            return None

    class _FakeWebView:
        def __init__(self):
            self.html_calls = []

        def setHtml(self, html_str):
            self.html_calls.append(html_str)

        def print(self, _printer):
            pass

        def deleteLater(self):
            pass

    container = SimpleNamespace(
        plugin_manager=_FakePluginManager(),
        config=None,
        external_tool_manager=None,
    )
    widget = mi.MarkdownInterface(container=container)
    qtbot.addWidget(widget)

    payload = (
        "# 预览标题\n\n"
        "<script>alert(1)</script>\n\n"
        '<img src="images/a.png" onerror="alert(1)">\n\n'
        '<div data-html-injection-marker="inert-canary">内容</div>\n\n'
        "[坏链](javascript:alert(1))\n"
    )
    widget.editor.setText(payload)

    # 1. 验证预览路径 update_preview
    fake_preview = _FakeWebView()
    widget.webview = fake_preview
    widget.update_preview()

    assert len(fake_preview.html_calls) == 1
    preview_html = fake_preview.html_calls[0]
    assert "<script" not in preview_html
    assert "onerror" not in preview_html
    assert 'data-html-injection-marker="inert-canary"' not in preview_html
    assert "javascript:" not in preview_html
    assert "<h1>预览标题</h1>" in preview_html
    assert 'src="images/a.png"' in preview_html

    # 2. 验证浅色背景打印/PDF 导出路径 export_file -> temp_browser.setHtml
    captured_browsers = []

    def _fake_text_browser():
        browser = _FakeWebView()
        captured_browsers.append(browser)
        return browser

    out_pdf = tmp_path / "out.pdf"
    monkeypatch.setattr(mi, "QTextBrowser", _fake_text_browser)
    monkeypatch.setattr(
        mi.QFileDialog,
        "getSaveFileName",
        lambda *_a, **_kw: (str(out_pdf), "PDF Files (*.pdf)"),
    )
    monkeypatch.setattr(widget, "on_export_finished", lambda *_a, **_kw: None)

    widget.format_combo.setCurrentIndex(0)  # pdf
    widget.bg_combo.setCurrentText("白色背景")
    widget.export_file()

    assert len(captured_browsers) == 1
    assert len(captured_browsers[0].html_calls) == 1
    export_html = captured_browsers[0].html_calls[0]
    assert "<script" not in export_html
    assert "onerror" not in export_html
    assert 'data-html-injection-marker="inert-canary"' not in export_html
    assert "javascript:" not in export_html
    assert "<h1>预览标题</h1>" in export_html
    assert 'src="images/a.png"' in export_html

