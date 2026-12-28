"""Markdown 渲染输出 HTML 白名单清理辅助模块。

使用 nh3（基于 Ammonia 的 Rust HTML 清理库）按白名单剥离危险标签、
事件处理属性、未知/自定义注入属性与不安全 URL 协议，
同时保留常见 Markdown 排版、codehilite 代码高亮与 toc 锚点所需结构。
"""
from __future__ import annotations

import nh3

ALLOWED_TAGS: set[str] = {
    "h1", "h2", "h3", "h4", "h5", "h6",
    "p", "br", "hr",
    "ul", "ol", "li",
    "blockquote", "pre", "code", "span", "div",
    "strong", "em", "del",
    "a", "img",
    "table", "thead", "tbody", "tr", "th", "td",
    "sup", "sub",
    "dl", "dt", "dd",
}

ALLOWED_ATTRIBUTES: dict[str, set[str]] = {
    "*": {"class", "id", "title"},
    "a": {"href"},
    "img": {"src", "alt", "width", "height"},
    "th": {"align", "colspan", "rowspan"},
    "td": {"align", "colspan", "rowspan"},
    "ol": {"start"},
}

ALLOWED_URL_SCHEMES: set[str] = {"http", "https", "mailto"}

CLEAN_CONTENT_TAGS: set[str] = {
    "script",
    "style",
    "iframe",
    "svg",
    "object",
    "embed",
}


def sanitize_markdown_html(html_content: str) -> str:
    """对 Markdown 渲染生成的 HTML 片段执行白名单清理。"""
    if not html_content:
        return ""
    return nh3.clean(
        html_content,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        url_schemes=ALLOWED_URL_SCHEMES,
        clean_content_tags=CLEAN_CONTENT_TAGS,
    )
