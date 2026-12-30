"""无障碍 HTML5 文档构建器、主题 CSS 对比度与 Markdown 工作流集成测试。"""
from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import Theme, setTheme

from core.features.text.html_document import (
    DARK_PALETTE,
    DEFAULT_HTML_LANG,
    LIGHT_PALETTE,
    build_html_document,
    build_markdown_css,
    build_markdown_style_tag,
    normalize_html_lang,
)
from core.features.text.markdown_converter import MarkdownConverter
from ui.design_system import contrast_ratio


def _extract_css_property(css: str, selector: str, prop: str) -> str:
    """从 CSS 文本中提取指定选择器的某个属性值。"""
    block_pattern = re.compile(
        rf"(?:^|\n)\s*{re.escape(selector)}\s*\{{([^}}]*)\}}",
        re.IGNORECASE | re.DOTALL,
    )
    match = block_pattern.search(css)
    assert match is not None, f"未在 CSS 中找到选择器 {selector!r}"
    prop_pattern = re.compile(rf"(?:^|[\s;]){re.escape(prop)}\s*:\s*([^;]+);", re.IGNORECASE)
    prop_match = prop_pattern.search(match.group(1))
    assert prop_match is not None, f"选择器 {selector!r} 中缺少属性 {prop!r}"
    return prop_match.group(1).strip()


def test_build_html_document_emits_wcag_structure_and_escapes_title():
    doc = build_html_document(
        "<h1>标题</h1><p>正文</p>",
        title='report<script>"&".md',
        css="body { color: #1a1a1a; }",
        extra_head='<meta name="x-math" content="enabled">',
    )

    assert doc.startswith("<!DOCTYPE html>\n")
    assert f'<html lang="{DEFAULT_HTML_LANG}">' in doc
    assert '<meta charset="utf-8">' in doc
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in doc
    assert "<title>report&lt;script&gt;&quot;&amp;&quot;.md</title>" in doc
    assert "<style>" in doc and "body { color: #1a1a1a; }" in doc
    assert '<meta name="x-math" content="enabled">' in doc
    assert "<body>\n<main>\n<h1>标题</h1><p>正文</p>\n</main>\n</body>" in doc


def test_build_html_document_supports_configurable_lang_and_fallback():
    en_doc = build_html_document("<p>Hello</p>", title="en.md", lang="en")
    assert '<html lang="en">' in en_doc

    fallback_doc = build_html_document("<p>默认</p>", title="zh.md", lang="   ")
    assert f'<html lang="{DEFAULT_HTML_LANG}">' in fallback_doc
    assert normalize_html_lang(None) == DEFAULT_HTML_LANG

    escaped_lang_doc = build_html_document("<p>x</p>", lang='en" onclick="alert(1)')
    assert 'lang="en&quot; onclick=&quot;alert(1)"' in escaped_lang_doc


def test_build_markdown_css_is_qtextbrowser_compatible_and_keeps_link_underlines():
    for dark in (False, True):
        css = build_markdown_css(dark=dark, standalone=False)
        assert "var(" not in css, "QTextBrowser 不支持 CSS 自定义属性 var(...)"
        assert ":focus-visible" not in css, "QTextBrowser 不支持 :focus-visible 伪类"
        assert "@media" not in css, "QTextBrowser 不支持 @media 查询"
        assert _extract_css_property(css, "a", "text-decoration").lower() == "underline"
        assert "text-decoration: none" not in css.lower()

        style_tag = build_markdown_style_tag(dark=dark, extra_css=".codehilite { color: #000; }")
        assert style_tag.startswith("<style>") and style_tag.endswith("</style>")
        assert ".codehilite { color: #000; }" in style_tag


def test_build_markdown_css_standalone_includes_focus_reflow_and_dark_media():
    light_standalone = build_markdown_css(dark=False, standalone=True)
    assert "a:focus-visible" in light_standalone
    assert "summary:focus-visible" in light_standalone
    assert ".skip-link:focus-visible" in light_standalone
    assert "a:focus," in light_standalone
    assert "@media (max-width: 600px)" in light_standalone
    assert "overflow-wrap: break-word" in light_standalone
    assert ".table-wrap" in light_standalone
    assert "overflow-x: auto" in light_standalone
    assert "display: block" not in light_standalone
    assert "@media (prefers-color-scheme: dark)" in light_standalone
    assert DARK_PALETTE.background in light_standalone
    assert DARK_PALETTE.text in light_standalone
    assert DARK_PALETTE.link in light_standalone
    assert DARK_PALETTE.blockquote_text in light_standalone
    assert DARK_PALETTE.code_text in light_standalone
    assert DARK_PALETTE.code_bg in light_standalone
    assert "text-decoration: none" not in light_standalone.lower()

    dark_standalone = build_markdown_css(dark=True, standalone=True)
    assert "a:focus-visible" in dark_standalone
    assert "@media (max-width: 600px)" in dark_standalone
    assert "@media (prefers-color-scheme: dark)" not in dark_standalone


def test_build_html_document_standalone_skip_link_table_wrap_and_non_nested_main():
    table_body = "<h1>报告</h1><table><thead><tr><th scope=\"col\">列</th></tr></thead><tbody><tr><td>值</td></tr></tbody></table>"
    doc = build_html_document(table_body, title="report.md", lang="zh-CN", standalone=True)
    assert '<a class="skip-link" href="#main-content">跳至主要内容</a>' in doc
    assert '<main id="main-content">' in doc and "</main>" in doc
    assert '<div class="table-wrap"><table>' in doc
    assert "</table></div>" in doc

    en_doc = build_html_document("<p>Hello</p>", title="en.md", lang="en-US", standalone=True)
    assert '<a class="skip-link" href="#main-content">Skip to main content</a>' in en_doc

    # 正文已有 <main> 时不得嵌套 <main>
    with_main_no_id = "<header><h1>顶栏</h1></header><main><p>主体</p></main><footer>底部</footer>"
    dedup_doc = build_html_document(with_main_no_id, title="main.md", standalone=True)
    assert dedup_doc.lower().count("<main") == 1
    assert '<main id="main-content">' in dedup_doc
    assert '<a class="skip-link" href="#main-content">' in dedup_doc

    with_main_custom_id = '<main id="doc-body"><p>主体</p></main>'
    custom_id_doc = build_html_document(with_main_custom_id, title="custom.md", standalone=True)
    assert custom_id_doc.lower().count("<main") == 1
    assert '<main id="doc-body">' in custom_id_doc
    assert '<a class="skip-link" href="#doc-body">' in custom_id_doc

    # 已有 .table-wrap 包裹的表格不重复包裹
    already_wrapped = '<div class="table-wrap"><table><tr><td>A</td></tr></table></div>'
    wrapped_doc = build_html_document(already_wrapped, title="t.md", standalone=True)
    assert wrapped_doc.count('class="table-wrap"') == 1


def test_palette_contrast_ratios_meet_wcag_aa():
    assert LIGHT_PALETTE.blockquote_text.lower() == "#595959"
    assert LIGHT_PALETTE.background.lower() == "#ffffff"
    assert DARK_PALETTE.blockquote_text.lower() == "#b3b3b3"
    assert DARK_PALETTE.background.lower() == "#2b2b2b"
    assert DARK_PALETTE.code_text.lower() == "#f0b8a0"
    assert DARK_PALETTE.code_bg.lower() == "#3c3c3c"

    pairs = [
        ("light/body", LIGHT_PALETTE.text, LIGHT_PALETTE.background),
        ("light/link", LIGHT_PALETTE.link, LIGHT_PALETTE.background),
        ("light/blockquote", LIGHT_PALETTE.blockquote_text, LIGHT_PALETTE.background),
        ("light/code", LIGHT_PALETTE.code_text, LIGHT_PALETTE.code_bg),
        ("dark/body", DARK_PALETTE.text, DARK_PALETTE.background),
        ("dark/link", DARK_PALETTE.link, DARK_PALETTE.background),
        ("dark/blockquote", DARK_PALETTE.blockquote_text, DARK_PALETTE.background),
        ("dark/code", DARK_PALETTE.code_text, DARK_PALETTE.code_bg),
    ]
    for label, fg, bg in pairs:
        ratio = contrast_ratio(fg, bg)
        assert ratio >= 4.5, f"{label} ({fg} on {bg}) 对比度 {ratio:.2f}:1 < 4.5:1"


def test_markdown_converter_basic_emits_accessible_html_and_respects_lang(tmp_path):
    src = tmp_path / "sample.md"
    out_default = tmp_path / "sample_default.html"
    out_en = tmp_path / "sample_en.html"
    out_no_css = tmp_path / "sample_nocss.html"
    src.write_text("# 标题\n\n> 引用文字\n\n[链接](https://example.com)\n", encoding="utf-8")

    converter = MarkdownConverter()
    assert converter._md_to_html_basic(str(src), str(out_default), True, lambda _m: None) is True
    html_default = out_default.read_text(encoding="utf-8")
    assert html_default.startswith("<!DOCTYPE html>\n")
    assert '<html lang="zh-CN">' in html_default
    assert '<meta charset="utf-8">' in html_default
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in html_default
    assert "<title>sample.md</title>" in html_default
    assert '<a class="skip-link" href="#main-content">' in html_default
    assert '<main id="main-content">' in html_default and "</main>" in html_default
    assert "text-decoration: underline;" in html_default
    assert ":focus-visible" in html_default
    assert "@media (max-width: 600px)" in html_default
    assert "@media (prefers-color-scheme: dark)" in html_default
    assert "#595959" in html_default

    assert converter._md_to_html_basic(str(src), str(out_en), True, lambda _m: None, lang="en") is True
    html_en = out_en.read_text(encoding="utf-8")
    assert '<html lang="en">' in html_en
    assert '<a class="skip-link" href="#main-content">Skip to main content</a>' in html_en

    assert converter._md_to_html_basic(str(src), str(out_no_css), False, lambda _m: None) is True
    html_no_css = out_no_css.read_text(encoding="utf-8")
    assert "<style>" not in html_no_css
    assert '<html lang="zh-CN">' in html_no_css
    assert '<main id="main-content">' in html_no_css


def test_markdown_converter_pandoc_passes_lang_metadata(tmp_path, monkeypatch):
    class _StubPandocTool:
        def check_installed(self):
            return True

        def get_path(self):
            return "/usr/bin/pandoc"

    src = tmp_path / "doc.md"
    out = tmp_path / "doc.html"
    src.write_text("# Hello\n", encoding="utf-8")

    captured_cmds: list[list[str]] = []

    def _fake_run(cmd, check=True, capture_output=True):
        captured_cmds.append(list(cmd))
        out_path = cmd[cmd.index("-o") + 1]
        with open(out_path, "w", encoding="utf-8") as f:
            f.write('<!DOCTYPE html><html lang="zh-CN"><head><title>doc.md</title></head><body><p>Hello</p></body></html>')
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr("subprocess.run", _fake_run)

    converter = MarkdownConverter()
    converter.pandoc_tool = _StubPandocTool()

    assert converter._md_to_html_pandoc(str(src), str(out), lambda _m: None) is True
    assert converter._md_to_html_pandoc(str(src), str(out), lambda _m: None, lang="en") is True

    default_cmd, en_cmd = captured_cmds
    for cmd, expected_lang in ((default_cmd, "zh-CN"), (en_cmd, "en")):
        sep_idx = cmd.index("--")
        lang_arg = f"lang={expected_lang}"
        assert lang_arg in cmd
        lang_idx = cmd.index(lang_arg)
        assert lang_idx > 0 and cmd[lang_idx - 1] == "--metadata"
        assert lang_idx < sep_idx
        assert "title=doc.md" in cmd[:sep_idx]


def test_markdown_interface_css_and_accessible_html_for_preview_and_light_pdf(
    qtbot, tmp_path, monkeypatch
):
    from ui.interfaces.text import markdown_interface as mi

    class _FakeHighlightPlugin:
        def get_css(self, style_name: str) -> str:
            return f"/* pygments-{style_name} */ .codehilite .k {{ font-weight: bold; }}"

    class _FakeMathPlugin:
        def get_header_code(self) -> str:
            return '<script id="mathjax-stub" src="mathjax.js"></script>'

    class _FakePluginManager:
        def __init__(self):
            self._hl = _FakeHighlightPlugin()
            self._math = _FakeMathPlugin()

        def get_preferred_plugin(self, cap, _config):
            if cap == "syntax_highlight":
                return self._hl
            if cap == "math_render":
                return self._math
            return None

    class _FakeWebView:
        def __init__(self):
            self.html_calls: list[str] = []

        def setHtml(self, html_str: str):
            self.html_calls.append(html_str)

        def setStyleSheet(self, _style: str):
            pass

        def print(self, _printer):
            pass

        def deleteLater(self):
            pass

    setTheme(Theme.LIGHT)
    QApplication.processEvents()

    container = SimpleNamespace(
        plugin_manager=_FakePluginManager(),
        config=None,
        external_tool_manager=None,
    )
    widget = mi.MarkdownInterface(container=container)
    try:
        # 1. 验证浅色与深色模式下的 get_css_style 链接下划线与对比度
        light_css = widget.get_css_style(force_light=True)
        assert _extract_css_property(light_css, "a", "text-decoration").lower() == "underline"
        assert "/* pygments-default */" in light_css
        light_bg = _extract_css_property(light_css, "body", "background-color")
        light_bq = _extract_css_property(light_css, "blockquote", "color")
        assert contrast_ratio(light_bq, light_bg) >= 4.5

        setTheme(Theme.DARK)
        QApplication.processEvents()

        dark_css = widget.get_css_style(force_light=False)
        assert _extract_css_property(dark_css, "a", "text-decoration").lower() == "underline"
        assert "/* pygments-monokai */" in dark_css
        dark_bg = _extract_css_property(dark_css, "body", "background-color")
        dark_bq = _extract_css_property(dark_css, "blockquote", "color")
        dark_code_fg = _extract_css_property(dark_css, "code", "color")
        dark_code_bg = _extract_css_property(dark_css, "code", "background-color")
        assert contrast_ratio(dark_bq, dark_bg) >= 4.5
        assert contrast_ratio(dark_code_fg, dark_code_bg) >= 4.5

        # force_light=True 在深色模式下仍强制输出浅色样式
        forced_light_css = widget.get_css_style(force_light=True)
        assert "/* pygments-default */" in forced_light_css
        assert _extract_css_property(forced_light_css, "body", "background-color").lower() == "#ffffff"

        # 2. 验证 update_preview 输出完整无障碍 HTML 并保留语法高亮与数学公式头
        widget.editor.setText("# 标题\n\n> 引用\n\n```python\nprint(1)\n```\n")
        fake_preview = _FakeWebView()
        monkeypatch.setattr(widget, "webview", fake_preview)
        widget.update_preview()

        assert len(fake_preview.html_calls) == 1
        preview_html = fake_preview.html_calls[0]
        assert preview_html.startswith("<!DOCTYPE html>\n")
        assert '<html lang="zh-CN">' in preview_html
        assert '<meta charset="utf-8">' in preview_html
        assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in preview_html
        assert "<main>" in preview_html and "</main>" in preview_html
        assert "/* pygments-monokai */" in preview_html
        assert 'id="mathjax-stub"' in preview_html

        # 3. 验证 export_file 强制浅色 PDF 打印路径输出完整无障碍 HTML 并保留高亮与数学公式头
        captured_browsers: list[_FakeWebView] = []

        def _fake_text_browser():
            browser = _FakeWebView()
            captured_browsers.append(browser)
            return browser

        out_pdf = tmp_path / "export.pdf"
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
        print_html = captured_browsers[0].html_calls[0]
        assert print_html.startswith("<!DOCTYPE html>\n")
        assert '<html lang="zh-CN">' in print_html
        assert '<meta charset="utf-8">' in print_html
        assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in print_html
        assert "<main>" in print_html and "</main>" in print_html
        assert "/* pygments-default */" in print_html
        assert 'id="mathjax-stub"' in print_html
        assert _extract_css_property(print_html, "body", "background-color").lower() == "#ffffff"
    finally:
        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()
        setTheme(Theme.LIGHT)
        QApplication.processEvents()


def _cleanup_markdown_widget(widget) -> None:
    """安全关闭并销毁 MarkdownInterface，避免跨测试残留主题监听或定时器。"""
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()
    setTheme(Theme.LIGHT)
    QApplication.processEvents()


def test_markdown_interface_debounces_typing_burst_and_preserves_sanitization(
    qtbot, monkeypatch
):
    from ui.interfaces.text import markdown_interface as mi

    class _FakePluginManager:
        def get_preferred_plugin(self, _cap, _config):
            return None

    class _FakeWebView:
        def __init__(self):
            self.html_calls: list[str] = []

        def setHtml(self, html_str: str):
            self.html_calls.append(html_str)

        def setStyleSheet(self, _style: str):
            pass

    setTheme(Theme.LIGHT)
    QApplication.processEvents()

    container = SimpleNamespace(
        plugin_manager=_FakePluginManager(),
        config=None,
        external_tool_manager=None,
    )
    widget = mi.MarkdownInterface(container=container)
    try:
        assert widget._preview_timer.isSingleShot() is True
        assert 150 <= widget._preview_timer.interval() <= 250

        # 未初始化 webview 时，编辑文本不应启动防抖定时器
        widget.editor.setText("# 初始未挂载预览")
        assert widget._preview_timer.isActive() is False

        fake_preview = _FakeWebView()
        monkeypatch.setattr(widget, "webview", fake_preview)

        # 模拟 20 次连续按键突发（优化前直接绑定 textChanged 会同步触发 20 次完整渲染）
        burst_count = 20
        text_changed_count = 0

        def _count_text_changed():
            nonlocal text_changed_count
            text_changed_count += 1

        widget.editor.textChanged.connect(_count_text_changed)

        for i in range(1, burst_count + 1):
            widget.editor.setText(
                f"# 第 {i} 次按键\n\n"
                "<script>alert(1)</script>\n\n"
                '<img src="pic.png" onerror="alert(1)">\n\n'
                "[坏链](javascript:alert(1))\n"
            )

        assert text_changed_count == burst_count
        assert widget._preview_timer.isActive() is True
        assert len(fake_preview.html_calls) == 0

        # 等待防抖窗口结束：20 次按键突发合并为 1 次预览渲染
        qtbot.waitUntil(
            lambda: len(fake_preview.html_calls) == 1,
            timeout=widget._preview_debounce_ms + 1000,
        )
        assert widget._preview_timer.isActive() is False
        assert len(fake_preview.html_calls) == 1
        assert len(fake_preview.html_calls) < text_changed_count

        rendered_html = fake_preview.html_calls[0]
        assert f"<h1>第 {burst_count} 次按键</h1>" in rendered_html
        assert "<script" not in rendered_html
        assert "onerror" not in rendered_html
        assert "javascript:" not in rendered_html
        assert 'src="pic.png"' in rendered_html

        # 直接调用 update_preview 应取消挂起的防抖定时器，不再触发延迟重复渲染
        widget.editor.setText("# 直接刷新测试")
        assert widget._preview_timer.isActive() is True
        widget.update_preview()
        assert widget._preview_timer.isActive() is False
        assert len(fake_preview.html_calls) == 2

        qtbot.wait(widget._preview_debounce_ms + 80)
        assert len(fake_preview.html_calls) == 2
        assert "<h1>直接刷新测试</h1>" in fake_preview.html_calls[-1]
    finally:
        _cleanup_markdown_widget(widget)


def test_markdown_interface_init_webview_renders_once(qtbot, monkeypatch):
    from ui.interfaces.text import markdown_interface as mi

    class _FakePluginManager:
        def get_preferred_plugin(self, _cap, _config):
            return None

    class _CountingTextBrowser(mi.QTextBrowser):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.html_calls: list[str] = []

        def setHtml(self, html_str: str):
            self.html_calls.append(html_str)
            super().setHtml(html_str)

    setTheme(Theme.LIGHT)
    QApplication.processEvents()

    monkeypatch.setattr(mi, "QTextBrowser", _CountingTextBrowser)

    container = SimpleNamespace(
        plugin_manager=_FakePluginManager(),
        config=None,
        external_tool_manager=None,
    )
    widget = mi.MarkdownInterface(container=container)
    try:
        assert widget.webview is None
        widget.init_webview()

        assert isinstance(widget.webview, _CountingTextBrowser)
        assert len(widget.webview.html_calls) == 1
        assert "QTextBrowser" in widget.webview.styleSheet()
        assert "QTextBrowser:focus" in widget.webview.styleSheet()
        assert mi.Colors.focus_ring() in widget.webview.styleSheet()
        assert widget.webview.accessibleName()
        assert widget.webview.accessibleDescription()
        assert widget._preview_timer.isActive() is False
    finally:
        _cleanup_markdown_widget(widget)


def test_markdown_interface_caches_plugins_and_theme_css_with_invalidation(
    qtbot, monkeypatch
):
    from ui.interfaces.text import markdown_interface as mi

    class _CountingHighlightPlugin:
        def __init__(self, name: str, marker: str):
            self.name = name
            self.marker = marker
            self.css_calls: list[str] = []

        def get_css(self, style_name: str) -> str:
            self.css_calls.append(style_name)
            return f"/* {self.marker}-{style_name} */ .codehilite .k {{ font-weight: bold; }}"

    class _CountingMathPlugin:
        def get_header_code(self) -> str:
            return '<script id="math-cached" src="math.js"></script>'

    class _CountingPluginManager:
        def __init__(self):
            self.hl = _CountingHighlightPlugin("highlight_v1", "hl1")
            self.math = _CountingMathPlugin()
            self.lookup_counts: dict[str, int] = {}

        def get_preferred_plugin(self, cap, _config):
            self.lookup_counts[cap] = self.lookup_counts.get(cap, 0) + 1
            if cap == "syntax_highlight":
                return self.hl
            if cap == "math_render":
                return self.math
            return None

    class _FakeWebView:
        def __init__(self):
            self.html_calls: list[str] = []

        def setHtml(self, html_str: str):
            self.html_calls.append(html_str)

        def setStyleSheet(self, _style: str):
            pass

    setTheme(Theme.LIGHT)
    QApplication.processEvents()

    pm = _CountingPluginManager()
    container = SimpleNamespace(
        plugin_manager=pm,
        config=None,
        external_tool_manager=None,
    )
    widget = mi.MarkdownInterface(container=container)
    try:
        # 初始化阶段仅在 refresh_capabilities 中查询一次插件
        assert pm.lookup_counts.get("syntax_highlight") == 1
        assert pm.lookup_counts.get("math_render") == 1

        fake_preview = _FakeWebView()
        monkeypatch.setattr(widget, "webview", fake_preview)

        # 浅色模式下连续渲染 5 次：不重复查询插件，且 CSS 仅生成 1 次
        for _ in range(5):
            widget.update_preview()

        assert pm.lookup_counts.get("syntax_highlight") == 1
        assert pm.lookup_counts.get("math_render") == 1
        assert pm.hl.css_calls == ["default"]

        # 切换深色模式：生成 monokai CSS 并缓存；force_light=True 命中已缓存的浅色 CSS
        setTheme(Theme.DARK)
        QApplication.processEvents()

        dark_css_1 = widget.get_css_style(force_light=False)
        dark_css_2 = widget.get_css_style(force_light=False)
        assert dark_css_1 == dark_css_2
        assert "/* hl1-monokai */" in dark_css_1
        assert pm.hl.css_calls.count("monokai") == 1

        forced_light_css = widget.get_css_style(force_light=True)
        assert "/* hl1-default */" in forced_light_css
        assert pm.hl.css_calls.count("default") == 1

        # refresh_capabilities 清空 CSS 缓存并刷新插件引用
        widget.refresh_capabilities()
        assert pm.lookup_counts.get("syntax_highlight") == 2
        assert pm.lookup_counts.get("math_render") == 2

        refreshed_dark_css = widget.get_css_style(force_light=False)
        assert "/* hl1-monokai */" in refreshed_dark_css
        assert pm.hl.css_calls.count("monokai") == 2

        # on_tool_status_changed 清空 CSS 缓存并立即生效新插件样式
        new_hl = _CountingHighlightPlugin("highlight_v2", "hl2")
        pm.hl = new_hl
        widget.on_tool_status_changed("highlight")

        updated_dark_css = widget.get_css_style(force_light=False)
        assert "/* hl2-monokai */" in updated_dark_css
        assert new_hl.css_calls == ["monokai"]
    finally:
        _cleanup_markdown_widget(widget)


def test_markdown_interface_export_flushes_pending_debounce_and_close_stops_timer(
    qtbot, tmp_path, monkeypatch
):
    from ui.interfaces.text import markdown_interface as mi

    class _FakePluginManager:
        def get_preferred_plugin(self, _cap, _config):
            return None

    class _FakeWebView:
        def __init__(self):
            self.html_calls: list[str] = []
            self.printed_htmls: list[str] = []

        def setHtml(self, html_str: str):
            self.html_calls.append(html_str)

        def setStyleSheet(self, _style: str):
            pass

        def print(self, _printer):
            self.printed_htmls.append(self.html_calls[-1] if self.html_calls else "")

    setTheme(Theme.LIGHT)
    QApplication.processEvents()

    container = SimpleNamespace(
        plugin_manager=_FakePluginManager(),
        config=None,
        external_tool_manager=None,
    )
    widget = mi.MarkdownInterface(container=container)
    try:
        fake_preview = _FakeWebView()
        monkeypatch.setattr(widget, "webview", fake_preview)

        widget.editor.setText("# 旧版本内容")
        widget.update_preview()
        assert len(fake_preview.html_calls) == 1
        assert "<h1>旧版本内容</h1>" in fake_preview.html_calls[-1]

        # 编辑新内容，此时防抖定时器处于激活状态，webview 仍保留旧 HTML
        widget.editor.setText("# 导出前最新内容")
        assert widget._preview_timer.isActive() is True
        assert len(fake_preview.html_calls) == 1

        out_pdf = tmp_path / "flushed.pdf"
        monkeypatch.setattr(
            mi.QFileDialog,
            "getSaveFileName",
            lambda *_a, **_kw: (str(out_pdf), "PDF Files (*.pdf)"),
        )
        monkeypatch.setattr(widget, "on_export_finished", lambda *_a, **_kw: None)

        widget.format_combo.setCurrentIndex(0)  # pdf
        widget.bg_combo.setCurrentText("跟随主题")
        widget.export_file()

        # export_file 打印前应自动 flush 防抖更新，确保不使用过期 HTML
        assert widget._preview_timer.isActive() is False
        assert len(fake_preview.printed_htmls) == 1
        assert "<h1>导出前最新内容</h1>" in fake_preview.printed_htmls[0]

        # 关闭组件时停止防抖定时器，防止已销毁控件被延迟回调
        render_count_before_close = len(fake_preview.html_calls)
        widget.editor.setText("# 关闭前未刷新内容")
        assert widget._preview_timer.isActive() is True

        widget.close()
        assert widget._preview_timer.isActive() is False

        qtbot.wait(widget._preview_debounce_ms + 80)
        assert len(fake_preview.html_calls) == render_count_before_close
    finally:
        _cleanup_markdown_widget(widget)

