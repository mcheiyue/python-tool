"""Markdown 转换链特征测试（蓝图 §4：纯文本输入，pandoc 缺席走纯 Python 分支）。

锁定 R6 改写后的 MarkdownConverter 回调契约与纯 Python 分支行为。
Pandoc 分支不在本测试范围（需真装 pandoc + LaTeX），由界面手工冒烟覆盖。
"""
import os
from types import SimpleNamespace

import pytest

from core.features.text.html_sanitizer import (
    sanitize_markdown_html,
    sanitize_pandoc_html_document,
)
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

    # core/batch.py:run 使用 1-based 进度且在循环头检查 should_stop：
    # progress 在检查之后触发，故在 curr==1 停止时仅处理完第 1 个文件，其余跳过
    events = {"finished": []}

    def on_progress(curr, total, msg):
        if curr == 1:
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
    assert progress == [(1, 1)]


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
    from PyQt6.QtCore import QCoreApplication, QEvent
    from PyQt6.QtWidgets import QApplication
    from ui.interfaces.text import markdown_interface as mi

    class _FakePluginManager:
        def get_preferred_plugin(self, _cap, _config):
            return None

    class _FakeWebView:
        def __init__(self):
            self.html_calls = []

        def setHtml(self, html_str):
            self.html_calls.append(html_str)

        def setStyleSheet(self, _style):
            pass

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
    try:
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
        monkeypatch.setattr(widget, "webview", fake_preview)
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
    finally:
        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()


def test_sanitize_markdown_html_allows_details_and_summary():
    raw = (
        '<details open onclick="alert(1)">'
        '<summary onmouseover="alert(1)">展开详情</summary>'
        "<p>折叠内容</p>"
        "</details>"
    )
    cleaned = sanitize_markdown_html(raw)

    assert '<details open="">' in cleaned
    assert "<summary>展开详情</summary>" in cleaned
    assert "<p>折叠内容</p>" in cleaned
    assert "onclick" not in cleaned
    assert "onmouseover" not in cleaned


def test_sanitize_markdown_html_task_list_checkbox_only():
    raw = (
        '<ul class="task-list">'
        '<li><label><input type="checkbox" checked="" disabled="" />已完成</label></li>'
        '<li><input type="CHECKBOX" class="task-list-item-checkbox" onclick="alert(1)" value="v" name="n" />待办</li>'
        '<li><input type="text" value="secret" /></li>'
        '<li><input type="password" /></li>'
        '<li><input type="submit" value="go" /></li>'
        "<li><input /></li>"
        "</ul>"
    )
    cleaned = sanitize_markdown_html(raw)

    assert '<input type="checkbox" checked="" disabled="">' in cleaned
    assert '<input type="checkbox" class="task-list-item-checkbox">' in cleaned
    assert "已完成" in cleaned and "待办" in cleaned
    assert "onclick" not in cleaned
    assert 'type="text"' not in cleaned
    assert 'type="password"' not in cleaned
    assert 'type="submit"' not in cleaned
    assert "<input>" not in cleaned
    assert cleaned.count("<input") == 2


def test_sanitize_markdown_html_safe_data_images_only():
    raw = (
        '<img src="data:image/png;base64,iVBORw0KGgo=" alt="png">'
        '<img src="data:image/jpeg;base64,/9j/4AAQ=" alt="jpeg">'
        '<img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7" alt="gif">'
        '<img src="data:image/webp;base64,UklGRh4AAABXRUJQVlA4" alt="webp">'
        '<img src="DATA:IMAGE/PNG;BASE64,iVBORw0KGgo=" alt="upper-png">'
        '<img src="data:image/svg+xml;base64,PHN2Zz4=" alt="svg-b64">'
        '<img src="data:image/svg+xml,<svg onload=alert(1)>" alt="svg-raw">'
        '<img src="data:text/html;base64,PHNjcmlwdD4=" alt="html-b64">'
        '<img src="data:image/png,not-base64" alt="raw-png">'
        '<a href="data:image/png;base64,iVBORw0KGgo=">data-img-link</a>'
        '<a href="data:text/html,<script>alert(1)</script>">data-html-link</a>'
        '<a href="da&#9;ta:text/html,boom">obfuscated-data-link</a>'
    )
    cleaned = sanitize_markdown_html(raw)

    assert 'src="data:image/png;base64,iVBORw0KGgo="' in cleaned
    assert 'src="data:image/jpeg;base64,/9j/4AAQ="' in cleaned
    assert 'src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"' in cleaned
    assert 'src="data:image/webp;base64,UklGRh4AAABXRUJQVlA4"' in cleaned
    assert 'src="DATA:IMAGE/PNG;BASE64,iVBORw0KGgo="' in cleaned

    assert "image/svg+xml" not in cleaned
    assert "data:text/html" not in cleaned
    assert "data:image/png,not-base64" not in cleaned
    assert 'href="data:' not in cleaned
    assert "obfuscated-data-link</a>" in cleaned


def test_sanitize_markdown_html_strips_style_attr_and_tag():
    raw = (
        '<p style="color:red;background:url(https://evil.example/leak)">保留文字</p>'
        "<style>body { display: none; }</style>"
    )
    cleaned = sanitize_markdown_html(raw)

    assert "style=" not in cleaned
    assert "<style" not in cleaned
    assert "display: none" not in cleaned
    assert "<p>保留文字</p>" in cleaned


def test_md_to_html_pandoc_sanitizes_xss_and_preserves_structure(tmp_path, monkeypatch):
    class _StubPandocTool:
        def check_installed(self):
            return True

        def get_path(self):
            return "/usr/bin/pandoc"

    converter = MarkdownConverter()
    converter.pandoc_tool = _StubPandocTool()

    src = tmp_path / "pandoc_doc.md"
    src.write_text("# 标题\n", encoding="utf-8")

    fake_pandoc_html = (
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" lang="" xml:lang="">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        '  <meta name="generator" content="pandoc" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0, user-scalable=yes" />\n'
        '  <meta http-equiv="refresh" content="0;url=javascript:alert(1)" />\n'
        '  <title>note<title-marker>"q".md</title>\n'
        "  <style>\n"
        "    code{white-space: pre-wrap;}\n"
        "  </style>\n"
        '  <script>alert("head-xss")</script>\n'
        "</head>\n"
        '<body onload="alert(1)">\n'
        '<header id="title-block-header">\n'
        '<h1 class="title">文档标题</h1>\n'
        "</header>\n"
        '<script>alert("body-xss")</script>\n'
        '<iframe src="https://evil.example"></iframe>\n'
        '<p style="color:red">安全正文</p>\n'
        "<style>.injected { display: none; }</style>\n"
        '<img src="images/pic.png" onerror="alert(1)" alt="pic" />\n'
        '<img src="data:image/png;base64,iVBORw0KGgo=" alt="inline-png" />\n'
        '<img src="data:image/svg+xml;base64,PHN2Zz4=" alt="svg-xss" />\n'
        '<a href="javascript:alert(1)">bad-js</a>\n'
        '<a href="data:image/png;base64,iVBORw0KGgo=">bad-data-link</a>\n'
        '<details open><summary>折叠标题</summary><p>折叠正文</p></details>\n'
        '<ul class="task-list">\n'
        '<li><label><input type="checkbox" checked="" disabled="" />已完成</label></li>\n'
        '<li><input type="text" value="blocked" /></li>\n'
        "</ul>\n"
        "</body>\n"
        "</html>\n"
    )

    def _fake_subprocess_run(cmd, check=True, capture_output=True):
        out_idx = cmd.index("-o") + 1
        out_path = cmd[out_idx]
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(fake_pandoc_html)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr("subprocess.run", _fake_subprocess_run)

    events = _run(
        converter.convert_markdown_to_html,
        files=[str(src)],
        output_dir=str(tmp_path),
        use_pandoc=True,
    )

    assert events["finished"] == [(1, 0)]
    out_html = (tmp_path / "pandoc_doc.html").read_text(encoding="utf-8")

    # 保留重建后的 HTML5 文档结构、安全 <head> 元素与应用受信任样式表
    assert out_html.startswith("<!DOCTYPE html>\n")
    assert '<html lang="zh-CN">\n' in out_html
    assert "xmlns=" not in out_html
    assert '<meta charset="utf-8" />' in out_html
    assert '<meta name="generator" content="pandoc" />' in out_html
    assert "code{white-space: pre-wrap;}" not in out_html
    assert "<style>" in out_html
    assert "text-decoration: underline;" in out_html
    assert "<title>note&lt;title-marker&gt;&quot;q&quot;.md</title>" in out_html
    assert '<header id="title-block-header">' in out_html
    assert '<h1 class="title">文档标题</h1>' in out_html

    # 剥离 <head> 与 <body> 中的所有 XSS 载荷与危险属性
    assert "<script" not in out_html
    assert "head-xss" not in out_html
    assert "body-xss" not in out_html
    assert "http-equiv" not in out_html
    assert "onload" not in out_html
    assert "onerror" not in out_html
    assert "<iframe" not in out_html
    assert "javascript:" not in out_html
    assert "image/svg+xml" not in out_html
    assert 'href="data:' not in out_html
    assert 'style="color:red"' not in out_html
    assert ".injected" not in out_html
    assert 'type="text"' not in out_html

    # 保留合法 Markdown 元素
    assert "<p>安全正文</p>" in out_html
    assert 'src="images/pic.png"' in out_html
    assert 'src="data:image/png;base64,iVBORw0KGgo="' in out_html
    assert '<details open="">' in out_html
    assert "<summary>折叠标题</summary>" in out_html
    assert '<input type="checkbox" checked="" disabled="">' in out_html


def test_sanitize_pandoc_html_document_idempotent_title_and_fragment_fallback():
    already_escaped = (
        "<!DOCTYPE html><html><head>"
        "<title>a&lt;b&gt;&quot;c&quot;.md</title>"
        "</head><body><p>ok</p></body></html>"
    )
    cleaned = sanitize_pandoc_html_document(already_escaped)
    assert "<title>a&lt;b&gt;&quot;c&quot;.md</title>" in cleaned
    assert "&amp;lt;" not in cleaned

    fragment = "<script>alert(1)</script><p>frag</p>"
    assert sanitize_pandoc_html_document(fragment) == "<p>frag</p>"


def test_sanitize_pandoc_html_document_blocks_head_breakout_and_trailing_markup():
    raw_html = (
        '<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n'
        '  <meta charset="utf-8" />\n  <title>doc</title>\n'
        '  </head><div data-bypass="1">INERT_HEAD_BYPASS_MARKER</div>\n'
        '  <script>alert("breakout")</script>\n'
        '</head>\n<body><p>hello</p></body>\n'
        '<div data-bypass="after">AFTER_BODY_MARKER</div>\n'
        '<script>alert("after")</script>\n'
        '</html>\n<img src="x" onerror="alert(1)">\n'
    )
    cleaned = sanitize_pandoc_html_document(raw_html)

    assert 'data-bypass="1"' not in cleaned
    assert "INERT_HEAD_BYPASS_MARKER" not in cleaned
    assert "AFTER_BODY_MARKER" not in cleaned
    assert "<script" not in cleaned
    assert "onerror" not in cleaned
    assert cleaned.lower().count("<head>") == 1
    assert cleaned.lower().count("</head>") == 1
    assert cleaned.lower().count("<body>") == 1
    assert cleaned.lower().count("</body>") == 1
    assert '<meta charset="utf-8" />' in cleaned
    assert "<title>doc</title>" in cleaned
    assert "<p>hello</p>" in cleaned


def test_sanitize_pandoc_html_document_blocks_title_breakout_and_untrusted_style():
    raw_html = (
        '<!DOCTYPE html>\n'
        '<html lang=\'en" onclick="alert(1)\' onclick="alert(2)" data-evil="1">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        '  <title>safe</title><script>alert("title-xss")</script>\n'
        "  <title>duplicate-title</title>\n"
        "  <style>body { background: url(https://evil.example/leak); }</style>\n"
        '  <style type="text/css">.hide { display: none; }</style>\n'
        '  <link rel="stylesheet" href="https://evil.example/a.css" />\n'
        "</head>\n"
        "<body><p>content</p></body>\n"
        "</html>\n"
    )
    cleaned = sanitize_pandoc_html_document(raw_html)

    assert '<html lang="en&quot; onclick=&quot;alert(1)">\n' in cleaned
    assert "alert(2)" not in cleaned
    assert 'data-evil="1"' not in cleaned
    assert "<script" not in cleaned
    assert "title-xss" not in cleaned
    assert "<title>safe</title>" in cleaned
    assert "duplicate-title" not in cleaned
    assert "<style" not in cleaned
    assert "evil.example" not in cleaned
    assert "<link" not in cleaned
    assert "<p>content</p>" in cleaned


def test_sanitize_pandoc_html_document_handles_multiple_heads_bodies_and_missing_head():
    multi_doc = (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta name="author" content="alice" />\n'
        "  <!-- <body>comment-body</body> -->\n"
        '  <meta name="desc" content="<body>meta-body</body>" />\n'
        "  <title>first <body> title</title>\n"
        "</head>\n"
        "<head>\n"
        '  <script>alert("second-head")</script>\n'
        '  <meta name="generator" content="pandoc" />\n'
        "</head>\n"
        '<body onload="alert(1)"><p>part1</p></body>\n'
        '<div data-bypass="mid">mid</div>\n'
        '<body onclick="alert(2)"><script>alert(3)</script><p>part2</p></body>\n'
        "</html>\n"
    )
    cleaned = sanitize_pandoc_html_document(multi_doc)

    assert cleaned.lower().count("<head>") == 1
    assert cleaned.lower().count("</head>") == 1
    assert cleaned.lower().count("<body>") == 1
    assert cleaned.lower().count("</body>") == 1
    assert '<html lang="en">\n' in cleaned
    assert '<meta name="author" content="alice" />' in cleaned
    assert '<meta name="generator" content="pandoc" />' in cleaned
    assert "<title>first &lt;body&gt; title</title>" in cleaned
    assert "second-head" not in cleaned
    assert "onload" not in cleaned
    assert "onclick" not in cleaned
    assert 'data-bypass="mid"' not in cleaned
    assert "<script" not in cleaned
    assert "<p>part1</p>" in cleaned
    assert "<p>part2</p>" in cleaned

    no_head_doc = '<!DOCTYPE html><html lang="fr"><body><p>bonjour</p></body></html>'
    cleaned_no_head = sanitize_pandoc_html_document(no_head_doc)
    assert cleaned_no_head.startswith('<!DOCTYPE html>\n<html lang="fr">\n<head>\n')
    assert '<meta charset="utf-8">' in cleaned_no_head
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in cleaned_no_head
    assert '<a class="skip-link" href="#main-content">' in cleaned_no_head
    assert '<main id="main-content">\n<p>bonjour</p>\n</main>' in cleaned_no_head


def test_sanitize_markdown_html_preserves_landmarks_and_valid_th_scope():
    raw = (
        '<nav aria-label="toc" onclick="alert(1)"><a href="#sec">目录</a></nav>'
        '<main><article><section>'
        '<figure><img src="images/chart.png" alt="图表"><figcaption>说明</figcaption></figure>'
        '<table><thead><tr>'
        '<th scope="col">列A</th>'
        '<th scope="ROW">行1</th>'
        '<th scope=" colgroup ">列组</th>'
        '<th scope="rowgroup">行组</th>'
        '<th scope="invalid-scope">非法</th>'
        '<th scope="col; onclick=alert(1)">注入</th>'
        '</tr></thead><tbody><tr><td scope="col">单元格</td></tr></tbody></table>'
        '</section></article></main>'
        '<footer><p>页脚</p></footer>'
    )
    cleaned = sanitize_markdown_html(raw)

    for tag in ("<nav>", "</nav>", "<main>", "</main>", "<article>", "<section>", "<figure>", "<figcaption>", "<footer>"):
        assert tag in cleaned
    assert "onclick" not in cleaned
    assert '<th scope="col">列A</th>' in cleaned
    assert '<th scope="row">行1</th>' in cleaned
    assert '<th scope="colgroup">列组</th>' in cleaned
    assert '<th scope="rowgroup">行组</th>' in cleaned
    assert "invalid-scope" not in cleaned
    assert '<th>非法</th>' in cleaned
    assert '<th>注入</th>' in cleaned
    assert '<td scope=' not in cleaned


def test_sanitize_pandoc_html_document_unifies_skeleton_and_avoids_nested_main():
    pandoc_with_main = (
        '<!DOCTYPE html><html lang="en"><head>'
        '<meta charset="utf-8" />'
        '<meta name="generator" content="pandoc" />'
        '<title>Guide</title>'
        '<style>.evil{display:none;}</style>'
        '</head><body>'
        '<header><h1>Guide</h1></header>'
        '<nav><a href="#s1">Section 1</a></nav>'
        '<main><section id="s1"><table><thead><tr><th scope="col">Name</th></tr></thead>'
        '<tbody><tr><td>Alpha</td></tr></tbody></table></section></main>'
        '<footer>End</footer>'
        '</body></html>'
    )
    from core.features.text.html_document import build_markdown_css

    cleaned = sanitize_pandoc_html_document(
        pandoc_with_main,
        css=build_markdown_css(dark=False, standalone=True),
    )

    assert cleaned.startswith("<!DOCTYPE html>\n")
    assert '<html lang="en">\n' in cleaned
    assert cleaned.lower().count("<main") == 1
    assert '<main id="main-content">' in cleaned
    assert '<a class="skip-link" href="#main-content">Skip to main content</a>' in cleaned
    assert "<nav>" in cleaned and "<footer>" in cleaned and "<section" in cleaned
    assert '<th scope="col">Name</th>' in cleaned
    assert '<div class="table-wrap"><table>' in cleaned
    assert ":focus-visible" in cleaned
    assert "@media (max-width: 600px)" in cleaned
    assert "@media (prefers-color-scheme: dark)" in cleaned
    assert ".evil" not in cleaned


def test_md_to_html_pandoc_respects_include_css_flag(tmp_path, monkeypatch):
    class _StubPandocTool:
        def check_installed(self):
            return True

        def get_path(self):
            return "/usr/bin/pandoc"

    converter = MarkdownConverter()
    converter.pandoc_tool = _StubPandocTool()

    src = tmp_path / "styled.md"
    src.write_text("# 样式测试\n", encoding="utf-8")

    fake_pandoc_html = (
        '<!DOCTYPE html><html lang="zh-CN"><head>'
        '<meta charset="utf-8" /><title>styled.md</title>'
        "<style>.untrusted { color: red; }</style>"
        "</head><body><h1>样式测试</h1></body></html>"
    )

    def _fake_subprocess_run(cmd, check=True, capture_output=True):
        out_path = cmd[cmd.index("-o") + 1]
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(fake_pandoc_html)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr("subprocess.run", _fake_subprocess_run)

    with_css_dir = tmp_path / "with_css"
    no_css_dir = tmp_path / "no_css"
    with_css_dir.mkdir()
    no_css_dir.mkdir()

    events_with_css = _run(
        converter.convert_markdown_to_html,
        files=[str(src)],
        output_dir=str(with_css_dir),
        use_pandoc=True,
        include_css=True,
    )
    assert events_with_css["finished"] == [(1, 0)]
    html_with_css = (with_css_dir / "styled.html").read_text(encoding="utf-8")
    assert ".untrusted" not in html_with_css
    assert "<style>" in html_with_css
    assert "text-decoration: underline;" in html_with_css

    events_no_css = _run(
        converter.convert_markdown_to_html,
        files=[str(src)],
        output_dir=str(no_css_dir),
        use_pandoc=True,
        include_css=False,
    )
    assert events_no_css["finished"] == [(1, 0)]
    html_no_css = (no_css_dir / "styled.html").read_text(encoding="utf-8")
    assert ".untrusted" not in html_no_css
    assert "<style>" not in html_no_css
    assert "<h1>样式测试</h1>" in html_no_css


