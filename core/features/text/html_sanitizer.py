"""Markdown 渲染输出 HTML 白名单清理辅助模块。

使用 nh3（基于 Ammonia 的 Rust HTML 清理库）按白名单剥离危险标签、
事件处理属性、未知/自定义注入属性与不安全 URL 协议，
同时保留常见 Markdown 排版、codehilite 代码高亮、toc 锚点、
details/summary 折叠块、任务列表复选框与安全光栅内联图片。

安全策略说明（关于 style）：
- Markdown 正文清理（sanitize_markdown_html）刻意默认剥离行内 style 属性
  与正文中的 <style> 标签（纳入 CLEAN_CONTENT_TAGS），以防 CSS 注入、
  界面伪装（UI redressing）与借助样式规则的数据外泄。
- 对于 Pandoc --standalone 完整文档（sanitize_pandoc_html_document），
  丢弃原始文档外层切片及 <head> 中不受信任的 <style> 块，仅提取经校验的 lang、
  安全的 <meta> 与转义后的 <title>，结合受信任的应用样式表与经
  sanitize_markdown_html 清洗后的正文内容，重建完整的 HTML5 文档骨架。
"""
from __future__ import annotations

import html
from html.parser import HTMLParser
import re

import nh3

from core.features.text.html_document import (
    DEFAULT_HTML_LANG,
    build_html_document,
    normalize_html_lang,
)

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
    "details", "summary",
    "input", "label",
    "header", "main", "nav", "footer", "section", "article",
    "figure", "figcaption",
}

# 安全策略：默认不包含行内 style 属性（结合 CLEAN_CONTENT_TAGS 中的 style 标签，
# 共同防止正文 CSS 注入与数据外泄）。
ALLOWED_ATTRIBUTES: dict[str, set[str]] = {
    "*": {"class", "id", "title"},
    "a": {"href"},
    "img": {"src", "alt", "width", "height"},
    "th": {"align", "colspan", "rowspan", "scope"},
    "td": {"align", "colspan", "rowspan"},
    "ol": {"start"},
    "details": {"open"},
    "input": {"type", "checked", "disabled"},
}

_ALLOWED_TH_SCOPES: set[str] = {"col", "row", "colgroup", "rowgroup"}

# 允许 "data" 进入 nh3 协议白名单后，由 _attribute_filter 严格二次校验：
# 仅放行 img[src] 上的 base64 光栅图片（png/jpeg/gif/webp），
# 严格拦截 data:image/svg+xml、非图片 data: 以及 a[href] 等其他标签上的 data:。
ALLOWED_URL_SCHEMES: set[str] = {"http", "https", "mailto", "data"}

CLEAN_CONTENT_TAGS: set[str] = {
    "script",
    "style",
    "iframe",
    "svg",
    "object",
    "embed",
}

_SAFE_DATA_IMAGE_PREFIXES: tuple[str, ...] = (
    "data:image/png;base64,",
    "data:image/jpeg;base64,",
    "data:image/gif;base64,",
    "data:image/webp;base64,",
)

_CONTROL_AND_SPACE_RE = re.compile(r"[\x00-\x20]+")
_INPUT_TAG_RE = re.compile(r"<input\b[^>]*>", re.IGNORECASE)
_CHECKBOX_TYPE_ATTR_RE = re.compile(r'(?:^|\s)type="checkbox"(?:\s|/?>|$)')

_TITLE_BLOCK_RE = re.compile(
    r"<title\b[^>]*>(.*?)</title>",
    re.IGNORECASE | re.DOTALL,
)
_SAFE_HEAD_META_ATTRS: set[str] = {"charset", "name", "content"}
_HEAD_DROP_CONTENT_TAGS: set[str] = {
    "script",
    "style",
    "iframe",
    "svg",
    "object",
    "embed",
    "noscript",
    "template",
}


def _attribute_filter(tag: str, attr: str, value: str) -> str | None:
    """对高风险标签/属性执行精细白名单过滤。"""
    if tag == "input":
        if attr == "type":
            return "checkbox" if value.strip().lower() == "checkbox" else None
        if attr in {"checked", "disabled"}:
            return ""
        if attr == "class":
            return value
        return None

    if tag == "details" and attr == "open":
        return ""

    if tag == "th" and attr == "scope":
        normalized_scope = value.strip().lower()
        return normalized_scope if normalized_scope in _ALLOWED_TH_SCOPES else None

    if attr in {"href", "src"}:
        compact_lower = _CONTROL_AND_SPACE_RE.sub("", value).lower()
        if compact_lower.startswith("data:"):
            stripped = value.strip()
            if (
                tag == "img"
                and attr == "src"
                and stripped.lower().startswith(_SAFE_DATA_IMAGE_PREFIXES)
            ):
                return stripped
            return None

    return value


def _strip_non_checkbox_inputs(cleaned_html: str) -> str:
    """移除不含 type=\"checkbox\" 的 <input> 标签（HTML5 中裸 <input> 默认为文本框）。"""
    def _keep_or_drop(match: re.Match[str]) -> str:
        tag_html = match.group(0)
        if _CHECKBOX_TYPE_ATTR_RE.search(tag_html):
            return tag_html
        return ""

    return _INPUT_TAG_RE.sub(_keep_or_drop, cleaned_html)


def sanitize_markdown_html(html_content: str) -> str:
    """对 Markdown 渲染生成的 HTML 片段执行白名单清理。"""
    if not html_content:
        return ""
    cleaned = nh3.clean(
        html_content,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        attribute_filter=_attribute_filter,
        url_schemes=ALLOWED_URL_SCHEMES,
        clean_content_tags=CLEAN_CONTENT_TAGS,
    )
    return _strip_non_checkbox_inputs(cleaned)


class _BodyLocator(HTMLParser):
    """定位文档中首个真实 <body> 起始标签与末个 </body> 闭合标签的字符偏移。"""

    def __init__(self, html_doc: str) -> None:
        super().__init__(convert_charrefs=False)
        self._line_starts: list[int] = [0]
        idx = html_doc.find("\n")
        while idx != -1:
            self._line_starts.append(idx + 1)
            idx = html_doc.find("\n", idx + 1)
        self._in_title = False
        self.first_body_open_start: int | None = None
        self.first_body_open_end: int | None = None
        self.last_body_close_start: int | None = None

    def _current_offset(self) -> int:
        line, col = self.getpos()
        return self._line_starts[line - 1] + col

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower == "title":
            self._in_title = True
            return
        if self._in_title:
            return
        if lower == "body" and self.first_body_open_start is None:
            start = self._current_offset()
            starttag_text = self.get_starttag_text() or ""
            self.first_body_open_start = start
            self.first_body_open_end = start + len(starttag_text)

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in {"title", "head"}:
            self._in_title = False
            return
        if self._in_title:
            return
        if lower == "body":
            self.last_body_close_start = self._current_offset()


def _split_document_body(html_doc: str) -> tuple[str, str] | None:
    """将完整 HTML 文档拆分为 (before_body, body_inner)；无 <body> 时返回 None。"""
    locator = _BodyLocator(html_doc)
    locator.feed(html_doc)
    locator.close()
    if locator.first_body_open_start is None or locator.first_body_open_end is None:
        return None
    before_body = html_doc[: locator.first_body_open_start]
    if (
        locator.last_body_close_start is not None
        and locator.last_body_close_start >= locator.first_body_open_end
    ):
        body_inner = html_doc[locator.first_body_open_end : locator.last_body_close_start]
    else:
        body_inner = html_doc[locator.first_body_open_end :]
    return before_body, body_inner


class _PandocHeadSanitizer(HTMLParser):
    """白名单提取 Pandoc 文档前置区域中的 lang、安全 <meta> 与转义后的 <title>。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._meta_parts: list[str] = []
        self._lang: str | None = None
        self._title: str | None = None
        self._has_title = False
        self._in_title = False
        self._title_chunks: list[str] = []
        self._drop_tag: str | None = None
        self._drop_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if self._drop_depth > 0:
            if lower == self._drop_tag:
                self._drop_depth += 1
            return
        if lower in _HEAD_DROP_CONTENT_TAGS:
            self._drop_tag = lower
            self._drop_depth = 1
            return
        if lower == "html" and self._lang is None:
            for k, v in attrs:
                if k.lower() == "lang" and v is not None:
                    cleaned_lang = html.unescape(v).strip()
                    if cleaned_lang:
                        self._lang = cleaned_lang
                    break
        elif lower == "meta":
            self._emit_safe_meta(attrs)
        elif lower == "title" and not self._has_title:
            self._in_title = True
            self._title_chunks = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if self._drop_depth > 0:
            return
        if lower == "meta":
            self._emit_safe_meta(attrs)

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if self._drop_depth > 0:
            if lower == self._drop_tag:
                self._drop_depth -= 1
                if self._drop_depth == 0:
                    self._drop_tag = None
            return
        if lower == "title" and self._in_title:
            raw_title = "".join(self._title_chunks)
            self._title = html.unescape(raw_title)
            self._has_title = True
            self._in_title = False
            self._title_chunks = []

    def handle_data(self, data: str) -> None:
        if self._drop_depth > 0:
            return
        if self._in_title:
            self._title_chunks.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._drop_depth > 0:
            return
        if self._in_title:
            self._title_chunks.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._drop_depth > 0:
            return
        if self._in_title:
            self._title_chunks.append(f"&#{name};")

    def _emit_safe_meta(self, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): v for k, v in attrs}
        if "http-equiv" in attr_map:
            return
        if "charset" not in attr_map and "name" not in attr_map:
            return
        safe_pairs: list[str] = []
        for k, v in attrs:
            key = k.lower()
            if key not in _SAFE_HEAD_META_ATTRS:
                continue
            val = "" if v is None else html.escape(html.unescape(v), quote=True)
            safe_pairs.append(f'{key}="{val}"')
        if safe_pairs:
            self._meta_parts.append(f"    <meta {' '.join(safe_pairs)} />")

    @property
    def lang(self) -> str | None:
        return self._lang

    @property
    def title(self) -> str | None:
        return self._title

    def get_sanitized_meta_parts(self) -> list[str]:
        return list(self._meta_parts)


def _extract_pandoc_head_metadata(before_body: str) -> tuple[str | None, str | None, list[str]]:
    """解析 <body> 之前全部内容，提取 lang、原始 title 与安全 `<meta>` 元素列表。"""
    def _escape_title_match(match: re.Match[str]) -> str:
        raw_title = match.group(1)
        safe_title = html.escape(html.unescape(raw_title), quote=True)
        return f"<title>{safe_title}</title>"

    normalized = _TITLE_BLOCK_RE.sub(_escape_title_match, before_body)
    parser = _PandocHeadSanitizer()
    parser.feed(normalized)
    parser.close()
    return parser.lang, parser.title, parser.get_sanitized_meta_parts()


def sanitize_pandoc_html_document(
    html_doc: str,
    *,
    css: str = "",
    default_lang: str = DEFAULT_HTML_LANG,
) -> str:
    """对 Pandoc --standalone 输出的完整 HTML 文档执行安全清理并通过 build_html_document 重建 HTML5 骨架。

    不再拼接原始 before_body/after_body 切片，也不透传 Pandoc <head> 中
    不受信任的 <style> 块；仅提取经过校验的 lang、安全的 <meta> 与转义后的
    <title>，结合受信任样式表 css 与经 sanitize_markdown_html 清洗后的正文
    交由 build_html_document(standalone=True) 统一生成无障碍 HTML5 文档。
    无 <body> 时回退为片段清理。
    """
    if not html_doc:
        return ""

    split_result = _split_document_body(html_doc)
    if split_result is None:
        return sanitize_markdown_html(html_doc)

    before_body, body_inner = split_result
    extracted_lang, extracted_title, meta_parts = _extract_pandoc_head_metadata(before_body)
    sanitized_body = sanitize_markdown_html(body_inner)
    extra_head = "\n".join(meta_parts)
    return build_html_document(
        sanitized_body,
        title=extracted_title if extracted_title is not None else "Markdown 文档",
        lang=extracted_lang or default_lang,
        css=css,
        extra_head=extra_head,
        standalone=True,
    )

