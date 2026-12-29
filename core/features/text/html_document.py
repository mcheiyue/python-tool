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

DEFAULT_HTML_LANG = "zh-CN"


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


def build_markdown_css(
    *,
    dark: bool = False,
    standalone: bool = False,
    extra_css: str = "",
) -> str:
    """构建 QTextBrowser 与现代浏览器均兼容的 Markdown 主题 CSS 样式文本。

    Args:
        dark: 是否使用深色主题。
        standalone: 是否用于独立导出的 HTML 页面（启用居中阅读列宽与外边距）。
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

    extra = extra_css.strip() if extra_css else ""
    if extra:
        return f"{base_css}\n{extra}"
    return base_css


def build_markdown_style_tag(
    *,
    dark: bool = False,
    standalone: bool = False,
    extra_css: str = "",
) -> str:
    """返回包含 `<style>...</style>` 标签的 Markdown 主题样式片段。"""
    css = build_markdown_css(dark=dark, standalone=standalone, extra_css=extra_css)
    return f"<style>\n{css}\n</style>"


def build_html_document(
    body_html: str,
    *,
    title: str = "Markdown 文档",
    lang: str = DEFAULT_HTML_LANG,
    css: str = "",
    style_tag: str = "",
    extra_head: str = "",
) -> str:
    """构建符合 WCAG 2.2 AA 结构要求的完整 HTML5 文档。

    Args:
        body_html: 已清洗的 Markdown 正文 HTML 片段（将被 `<main>` 包裹）。
        title: 文档标题，将通过 `html.escape(..., quote=True)` 转义。
        lang: BCP 47 语言代码（默认 `zh-CN`）。
        css: 原始 CSS 样式文本（非空时自动以 `<style>` 包裹）。
        style_tag: 已包含 `<style>...</style>` 的样式片段（优先与 `css` 并存，避免重复包裹）。
        extra_head: 额外注入 `<head>` 的受控片段（例如数学公式渲染头）。
    """
    safe_lang = html.escape(normalize_html_lang(lang), quote=True)
    safe_title = html.escape(title or "", quote=True)

    head_parts: list[str] = [
        '    <meta charset="utf-8">',
        '    <meta name="viewport" content="width=device-width, initial-scale=1">',
        f"    <title>{safe_title}</title>",
    ]

    if style_tag and style_tag.strip():
        head_parts.append(style_tag.strip())
    elif css and css.strip():
        head_parts.append(f"    <style>\n{css.strip()}\n    </style>")

    if extra_head and extra_head.strip():
        head_parts.append(extra_head.strip())

    head_inner = "\n".join(head_parts)
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{safe_lang}">\n'
        "<head>\n"
        f"{head_inner}\n"
        "</head>\n"
        "<body>\n"
        f"<main>\n{body_html}\n</main>\n"
        "</body>\n"
        "</html>\n"
    )
