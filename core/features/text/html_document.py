"""共享的无障碍 HTML5 文档构建与主题样式模块。

集中为 Markdown 独立 HTML 导出、QTextBrowser 实时预览以及强制浅色 PDF 打印
提供统一的 WCAG 2.2 AA 合规 HTML5 骨架与 CSS 2.1 兼容样式：
- 声明 `<!DOCTYPE html>`、`<html lang="...">`（默认 `zh-CN`）、`<meta charset="utf-8">`
  与 `<meta name="viewport" content="width=device-width, initial-scale=1">`（SC 3.1.1 / H57）。
- 使用 `html.escape(..., quote=True)` 转义 `<title>`，避免文件名特殊字符破坏结构或注入标记。
- 使用 `<main>` 地标包裹正文内容（SC 1.3.1 / ARIA11）。
- 为链接保留可见下划线 `text-decoration: underline`（SC 1.4.1 / G183 / F73）。
- 浅色与深色主题的引用块与行内代码色值均满足 >= 4.5:1 对比度（SC 1.4.3 / G18）。
- 仅使用 QTextBrowser 支持的 CSS 2.1 子集（不使用 `var(...)` 自定义属性或现代伪类选择器）。
"""
from __future__ import annotations

from dataclasses import dataclass
import html
from html.parser import HTMLParser
import re

DEFAULT_HTML_LANG = "zh-CN"
DEFAULT_MAIN_ID = "main-content"

_VOID_ELEMENTS: set[str] = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
_META_CHARSET_RE = re.compile(r"<meta\b[^>]*\bcharset\s*=", re.IGNORECASE)
_META_VIEWPORT_RE = re.compile(
    r"""<meta\b[^>]*\bname\s*=\s*["']viewport["']""",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class MarkdownThemePalette:
    """Markdown HTML 渲染主题配色令牌（均满足 WCAG 2.2 AA 对比度要求）。"""

    text: str
    background: str
    heading: str
    link: str
    blockquote_text: str
    blockquote_border: str
    code_text: str
    code_bg: str
    pre_bg: str
    border: str
    table_header_bg: str


# 浅色主题：blockquote #595959 on #ffffff (7.00:1)，inline code #c7254e on #f3f3f3 (5.05:1)
LIGHT_PALETTE = MarkdownThemePalette(
    text="#1a1a1a",
    background="#ffffff",
    heading="#2c3e50",
    link="#005a9e",
    blockquote_text="#595959",
    blockquote_border="#767676",
    code_text="#c7254e",
    code_bg="#f3f3f3",
    pre_bg="#f8f8f8",
    border="#767676",
    table_header_bg="#f5f5f5",
)

# 深色主题：blockquote #b3b3b3 on #2b2b2b (6.75:1)，inline code #f0b8a0 on #3c3c3c (6.34:1)
DARK_PALETTE = MarkdownThemePalette(
    text="#ffffff",
    background="#2b2b2b",
    heading="#9cdcfe",
    link="#60cdff",
    blockquote_text="#b3b3b3",
    blockquote_border="#8a8a8a",
    code_text="#f0b8a0",
    code_bg="#3c3c3c",
    pre_bg="#262626",
    border="#8a8a8a",
    table_header_bg="#353535",
)


def normalize_html_lang(lang: str | None = None) -> str:
    """规范化 BCP 47 语言代码，空值回退为默认语言 `zh-CN`。"""
    if not lang:
        return DEFAULT_HTML_LANG
    cleaned = lang.strip()
    return cleaned if cleaned else DEFAULT_HTML_LANG


def get_theme_palette(dark: bool = False) -> MarkdownThemePalette:
    """返回浅色或深色主题对应的配色令牌。"""
    return DARK_PALETTE if dark else LIGHT_PALETTE


def _build_standalone_css(palette: MarkdownThemePalette, *, dark: bool) -> str:
    """构建仅用于现代浏览器独立 HTML 导出的无障碍增强样式。"""
    standalone_rules = f"""
body {{
    box-sizing: border-box;
    overflow-wrap: break-word;
}}
a, code {{
    overflow-wrap: break-word;
    word-break: break-word;
}}
.skip-link {{
    position: absolute;
    left: -9999px;
    top: auto;
    width: 1px;
    height: 1px;
    overflow: hidden;
    text-decoration: underline;
}}
.skip-link:focus,
.skip-link:focus-visible {{
    position: fixed;
    left: 16px;
    top: 16px;
    width: auto;
    height: auto;
    overflow: visible;
    z-index: 1000;
    padding: 8px 14px;
    background-color: {palette.background};
    color: {palette.link};
    border: 2px solid {palette.link};
    border-radius: 4px;
    font-weight: bold;
    text-decoration: underline;
}}
a:focus,
summary:focus,
.skip-link:focus {{
    outline: 2px solid {palette.link};
    outline-offset: 2px;
}}
a:focus-visible,
summary:focus-visible,
.skip-link:focus-visible {{
    outline: 2px solid {palette.link};
    outline-offset: 2px;
}}
.table-wrap {{
    width: 100%;
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
    margin: 10px 0;
}}
.table-wrap table {{
    margin: 0;
}}
@media (max-width: 600px) {{
    body {{
        padding: 1em;
        max-width: 100%;
    }}
    pre {{
        overflow-x: auto;
        max-width: 100%;
    }}
    .table-wrap {{
        overflow-x: auto;
        max-width: 100%;
    }}
    th, td {{
        padding: 6px;
    }}
}}
""".strip()

    if not dark:
        dark_media = f"""
@media (prefers-color-scheme: dark) {{
    body {{
        color: {DARK_PALETTE.text};
        background-color: {DARK_PALETTE.background};
    }}
    h1, h2, h3 {{
        color: {DARK_PALETTE.heading};
        border-bottom-color: {DARK_PALETTE.border};
    }}
    a {{
        color: {DARK_PALETTE.link};
    }}
    a:focus,
    summary:focus,
    .skip-link:focus {{
        outline-color: {DARK_PALETTE.link};
    }}
    a:focus-visible,
    summary:focus-visible,
    .skip-link:focus-visible {{
        outline-color: {DARK_PALETTE.link};
    }}
    .skip-link:focus,
    .skip-link:focus-visible {{
        background-color: {DARK_PALETTE.background};
        color: {DARK_PALETTE.link};
        border-color: {DARK_PALETTE.link};
    }}
    code {{
        background-color: {DARK_PALETTE.code_bg};
        color: {DARK_PALETTE.code_text};
    }}
    pre {{
        background-color: {DARK_PALETTE.pre_bg};
        border-color: {DARK_PALETTE.border};
    }}
    blockquote {{
        border-left-color: {DARK_PALETTE.blockquote_border};
        color: {DARK_PALETTE.blockquote_text};
    }}
    table, th, td {{
        border-color: {DARK_PALETTE.border};
    }}
    th {{
        background-color: {DARK_PALETTE.table_header_bg};
        color: {DARK_PALETTE.text};
    }}
}}
""".strip()
        return f"{standalone_rules}\n{dark_media}"

    return standalone_rules


def build_markdown_css(
    *,
    dark: bool = False,
    standalone: bool = False,
    extra_css: str = "",
) -> str:
    """构建 QTextBrowser 与现代浏览器均兼容的 Markdown 主题 CSS 样式文本。

    Args:
        dark: 是否使用深色主题。
        standalone: 是否用于独立导出的 HTML 页面（启用居中阅读列宽、焦点环、
            320px 响应式回流与系统暗色模式适配；为 False 时严格保持 QTextBrowser CSS 2.1 子集）。
        extra_css: 附加 CSS（如 Pygments 代码高亮样式）。
    """
    palette = get_theme_palette(dark=dark)
    body_layout = (
        "padding: 2em; max-width: 900px; margin: 0 auto;"
        if standalone
        else "padding: 20px;"
    )

    base_css = f"""
body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", "Microsoft YaHei", Arial, sans-serif;
    line-height: 1.6;
    {body_layout}
    color: {palette.text};
    background-color: {palette.background};
}}
h1, h2, h3 {{
    margin-top: 20px;
    color: {palette.heading};
    border-bottom: 1px solid {palette.border};
}}
a {{
    color: {palette.link};
    text-decoration: underline;
}}
code {{
    padding: 2px 4px;
    border-radius: 4px;
    font-family: Consolas, monospace;
    font-size: 0.9em;
    background-color: {palette.code_bg};
    color: {palette.code_text};
}}
pre {{
    padding: 10px;
    margin: 10px 0;
    border-radius: 6px;
    background-color: {palette.pre_bg};
    border: 1px solid {palette.border};
    overflow: auto;
    white-space: pre-wrap;
    white-space: -moz-pre-wrap;
    white-space: -pre-wrap;
    white-space: -o-pre-wrap;
    word-wrap: break-word;
}}
blockquote {{
    border-left: 4px solid {palette.blockquote_border};
    padding-left: 12px;
    margin: 10px 0;
    color: {palette.blockquote_text};
}}
table {{
    border-collapse: collapse;
    width: 100%;
    margin: 10px 0;
    border: 1px solid {palette.border};
}}
th, td {{
    border: 1px solid {palette.border};
    padding: 8px;
}}
th {{
    background-color: {palette.table_header_bg};
    font-weight: bold;
    color: {palette.text};
}}
ul, ol {{
    padding-left: 20px;
}}
img {{
    max-width: 100%;
    border-radius: 4px;
}}
""".strip()

    parts = [base_css]
    if standalone:
        parts.append(_build_standalone_css(palette, dark=dark))

    extra = extra_css.strip() if extra_css else ""
    if extra:
        parts.append(extra)
    return "\n".join(parts)


def build_markdown_style_tag(
    *,
    dark: bool = False,
    standalone: bool = False,
    extra_css: str = "",
) -> str:
    """返回包含 `<style>...</style>` 标签的 Markdown 主题样式片段。"""
    css = build_markdown_css(dark=dark, standalone=standalone, extra_css=extra_css)
    return f"<style>\n{css}\n</style>"


class _OffsetHTMLParser(HTMLParser):
    """记录行起始偏移的 HTMLParser 基类，便于按字符偏移精确切片。"""

    def __init__(self, markup: str) -> None:
        super().__init__(convert_charrefs=False)
        self._markup = markup
        self._line_starts: list[int] = [0]
        idx = markup.find("\n")
        while idx != -1:
            self._line_starts.append(idx + 1)
            idx = markup.find("\n", idx + 1)

    def _current_offset(self) -> int:
        line, col = self.getpos()
        return self._line_starts[line - 1] + col


class _TableWrapLocator(_OffsetHTMLParser):
    """定位尚未包裹在 `.table-wrap` 内的顶层 `<table>...</table>` 区间。"""

    def __init__(self, markup: str) -> None:
        super().__init__(markup)
        self._wrap_div_stack: list[bool] = []
        self._table_depth = 0
        self._current_start: int | None = None
        self.ranges: list[tuple[int, int]] = []

    def _inside_table_wrap(self) -> bool:
        return any(self._wrap_div_stack)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower == "div":
            classes = {
                cls
                for k, v in attrs
                if k.lower() == "class" and v
                for cls in v.split()
            }
            self._wrap_div_stack.append("table-wrap" in classes)
        elif lower == "table":
            if self._table_depth == 0 and not self._inside_table_wrap():
                self._current_start = self._current_offset()
            self._table_depth += 1

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower == "div":
            if self._wrap_div_stack:
                self._wrap_div_stack.pop()
        elif lower == "table" and self._table_depth > 0:
            self._table_depth -= 1
            if self._table_depth == 0 and self._current_start is not None:
                close_start = self._current_offset()
                close_end = self._markup.find(">", close_start)
                if close_end != -1:
                    self.ranges.append((self._current_start, close_end + 1))
                self._current_start = None


def _wrap_tables_for_reflow(body_html: str) -> str:
    """将独立导出的顶层 `<table>` 包裹在 `<div class="table-wrap">` 中，保留表格语义并支持窄屏横向滚动。"""
    if not body_html or "<table" not in body_html.lower():
        return body_html
    locator = _TableWrapLocator(body_html)
    locator.feed(body_html)
    locator.close()
    if not locator.ranges:
        return body_html

    chunks: list[str] = []
    cursor = 0
    for start, end in locator.ranges:
        chunks.append(body_html[cursor:start])
        chunks.append('<div class="table-wrap">')
        chunks.append(body_html[start:end])
        chunks.append("</div>")
        cursor = end
    chunks.append(body_html[cursor:])
    return "".join(chunks)


class _MainElementLocator(_OffsetHTMLParser):
    """查找正文片段中首个 `<main>` 起始标签的位置与 `id` 属性。"""

    def __init__(self, markup: str) -> None:
        super().__init__(markup)
        self.main_start: int | None = None
        self.main_end: int | None = None
        self.main_id: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.main_start is not None:
            return
        if tag.lower() == "main":
            start = self._current_offset()
            starttag_text = self.get_starttag_text() or ""
            self.main_start = start
            self.main_end = start + len(starttag_text)
            for k, v in attrs:
                if k.lower() == "id" and v and v.strip():
                    self.main_id = html.unescape(v).strip()
                    break


def _skip_link_label(lang: str) -> str:
    return "Skip to main content" if lang.lower().startswith("en") else "跳至主要内容"


def _prepare_standalone_body(body_html: str, *, lang: str) -> str:
    """为独立 HTML 导出包裹表格容器、注入跳转链接并确保存在非嵌套的 `<main>` 地标。"""
    wrapped_body = _wrap_tables_for_reflow(body_html)
    label = _skip_link_label(lang)

    locator = _MainElementLocator(wrapped_body)
    locator.feed(wrapped_body)
    locator.close()

    if locator.main_start is not None and locator.main_end is not None:
        if locator.main_id:
            target_id = locator.main_id
            main_body = wrapped_body
        else:
            target_id = DEFAULT_MAIN_ID
            open_tag = wrapped_body[locator.main_start : locator.main_end]
            patched_tag = re.sub(
                r"^<main\b",
                f'<main id="{DEFAULT_MAIN_ID}"',
                open_tag,
                count=1,
                flags=re.IGNORECASE,
            )
            main_body = (
                wrapped_body[: locator.main_start]
                + patched_tag
                + wrapped_body[locator.main_end :]
            )
        safe_target = html.escape(target_id, quote=True)
        return f'<a class="skip-link" href="#{safe_target}">{label}</a>\n{main_body}'

    return (
        f'<a class="skip-link" href="#{DEFAULT_MAIN_ID}">{label}</a>\n'
        f'<main id="{DEFAULT_MAIN_ID}">\n'
        f"{wrapped_body}\n"
        "</main>"
    )


def build_html_document(
    body_html: str,
    *,
    title: str = "Markdown 文档",
    lang: str = DEFAULT_HTML_LANG,
    css: str = "",
    style_tag: str = "",
    extra_head: str = "",
    standalone: bool = False,
) -> str:
    """构建符合 WCAG 2.2 AA 结构要求的完整 HTML5 文档。

    Args:
        body_html: 已清洗的 Markdown 正文 HTML 片段（将被 `<main>` 包裹）。
        title: 文档标题，将通过 `html.escape(..., quote=True)` 转义。
        lang: BCP 47 语言代码（默认 `zh-CN`）。
        css: 原始 CSS 样式文本（非空时自动以 `<style>` 包裹）。
        style_tag: 已包含 `<style>...</style>` 的样式片段（优先与 `css` 并存，避免重复包裹）。
        extra_head: 额外注入 `<head>` 的受控片段（例如数学公式渲染头或 Pandoc 安全 `<meta>`）。
        standalone: 是否用于独立 HTML 导出（启用跳转链接、`<main id="main-content">`、
            防嵌套 `<main>` 与 `.table-wrap` 表格滚动容器）。
    """
    normalized_lang = normalize_html_lang(lang)
    safe_lang = html.escape(normalized_lang, quote=True)
    safe_title = html.escape(title or "", quote=True)
    extra_head_clean = extra_head.strip() if extra_head else ""

    head_parts: list[str] = []
    if not (extra_head_clean and _META_CHARSET_RE.search(extra_head_clean)):
        head_parts.append('    <meta charset="utf-8">')
    if not (extra_head_clean and _META_VIEWPORT_RE.search(extra_head_clean)):
        head_parts.append('    <meta name="viewport" content="width=device-width, initial-scale=1">')
    head_parts.append(f"    <title>{safe_title}</title>")

    if style_tag and style_tag.strip():
        head_parts.append(style_tag.strip())
    elif css and css.strip():
        head_parts.append(f"    <style>\n{css.strip()}\n    </style>")

    if extra_head_clean:
        head_parts.append(extra_head_clean)

    head_inner = "\n".join(head_parts)
    if standalone:
        body_inner = _prepare_standalone_body(body_html, lang=normalized_lang)
    else:
        body_inner = f"<main>\n{body_html}\n</main>"

    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{safe_lang}">\n'
        "<head>\n"
        f"{head_inner}\n"
        "</head>\n"
        "<body>\n"
        f"{body_inner}\n"
        "</body>\n"
        "</html>\n"
    )
