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
  仅保留文档 <head> 中由 Pandoc 自身生成的 <meta>/<style> 与转义后的 <title>，
  对 <body> 内容严格执行 sanitize_markdown_html，并剥离 <head> 中的危险标签。
"""
from __future__ import annotations

import html
from html.parser import HTMLParser
import re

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
    "details", "summary",
    "input", "label", "header",
}

# 安全策略：默认不包含行内 style 属性（结合 CLEAN_CONTENT_TAGS 中的 style 标签，
# 共同防止正文 CSS 注入与数据外泄）。
ALLOWED_ATTRIBUTES: dict[str, set[str]] = {
    "*": {"class", "id", "title"},
    "a": {"href"},
    "img": {"src", "alt", "width", "height"},
    "th": {"align", "colspan", "rowspan"},
    "td": {"align", "colspan", "rowspan"},
    "ol": {"start"},
    "details": {"open"},
    "input": {"type", "checked", "disabled"},
}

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

_BODY_BLOCK_RE = re.compile(
    r"(<body\b[^>]*>)(.*)(</body>)",
    re.IGNORECASE | re.DOTALL,
)
_HEAD_BLOCK_RE = re.compile(
    r"(<head\b[^>]*>)(.*?)(</head>)",
    re.IGNORECASE | re.DOTALL,
)
_TITLE_BLOCK_RE = re.compile(
    r"<title\b[^>]*>(.*?)</title>",
    re.IGNORECASE | re.DOTALL,
)
_SAFE_HEAD_META_ATTRS: set[str] = {"charset", "name", "content"}
_HEAD_DROP_CONTENT_TAGS: set[str] = {
    "script",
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


class _PandocHeadSanitizer(HTMLParser):
    """白名单清理 Pandoc 文档 <head> 区域，仅保留安全 <meta>、<title> 与 <style>。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._parts: list[str] = []
        self._in_title = False
        self._title_chunks: list[str] = []
        self._in_style = False
        self._style_chunks: list[str] = []
        self._style_type: str | None = None
        self._drop_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if self._drop_depth > 0:
            self._drop_depth += 1
            return
        if lower in _HEAD_DROP_CONTENT_TAGS:
            self._drop_depth = 1
            return
        if lower == "meta":
            self._emit_safe_meta(attrs)
        elif lower == "title":
            self._in_title = True
            self._title_chunks = []
        elif lower == "style":
            self._in_style = True
            self._style_chunks = []
            self._style_type = None
            for k, v in attrs:
                if k.lower() == "type" and v and v.strip().lower() == "text/css":
                    self._style_type = "text/css"
                    break

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if self._drop_depth > 0:
            return
        if lower == "meta":
            self._emit_safe_meta(attrs)

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if self._drop_depth > 0:
            self._drop_depth -= 1
            return
        if lower == "title" and self._in_title:
            raw_title = "".join(self._title_chunks)
            safe_title = html.escape(html.unescape(raw_title), quote=True)
            self._parts.append(f"  <title>{safe_title}</title>\n")
            self._in_title = False
            self._title_chunks = []
        elif lower == "style" and self._in_style:
            style_body = "".join(self._style_chunks)
            if self._style_type:
                self._parts.append(f'  <style type="{self._style_type}">{style_body}</style>\n')
            else:
                self._parts.append(f"  <style>{style_body}</style>\n")
            self._in_style = False
            self._style_chunks = []
            self._style_type = None

    def handle_data(self, data: str) -> None:
        if self._drop_depth > 0:
            return
        if self._in_title:
            self._title_chunks.append(data)
        elif self._in_style:
            self._style_chunks.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._in_title:
            self._title_chunks.append(f"&{name};")
        elif self._in_style:
            self._style_chunks.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._in_title:
            self._title_chunks.append(f"&#{name};")
        elif self._in_style:
            self._style_chunks.append(f"&#{name};")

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
            self._parts.append(f"  <meta {' '.join(safe_pairs)} />\n")

    def get_sanitized_head(self) -> str:
        if not self._parts:
            return ""
        return "\n" + "".join(self._parts)


def _sanitize_pandoc_head(head_inner: str) -> str:
    """清理 Pandoc <head> 内部内容并确保 <title> 安全转义。"""
    def _escape_title_match(match: re.Match[str]) -> str:
        raw_title = match.group(1)
        safe_title = html.escape(html.unescape(raw_title), quote=True)
        return f"<title>{safe_title}</title>"

    normalized = _TITLE_BLOCK_RE.sub(_escape_title_match, head_inner)
    parser = _PandocHeadSanitizer()
    parser.feed(normalized)
    parser.close()
    return parser.get_sanitized_head()


def sanitize_pandoc_html_document(html_doc: str) -> str:
    """对 Pandoc --standalone 输出的完整 HTML 文档执行安全清理。

    保留 Pandoc 文档框架以及 <head> 中的安全 <meta>、<style> 与转义后的 <title>，
    对 <body> 内容执行与基础模式一致的 sanitize_markdown_html 白名单清理，
    并移除 <head> 中的危险标签与 <body> 标签上的事件属性。
    """
    if not html_doc:
        return ""

    body_match = _BODY_BLOCK_RE.search(html_doc)
    if not body_match:
        return sanitize_markdown_html(html_doc)

    before_body = html_doc[: body_match.start()]
    body_inner = body_match.group(2)
    after_body = html_doc[body_match.end() :]

    head_match = _HEAD_BLOCK_RE.search(before_body)
    if head_match:
        sanitized_head = _sanitize_pandoc_head(head_match.group(2))
        before_body = (
            before_body[: head_match.start()]
            + f"<head>{sanitized_head}</head>"
            + before_body[head_match.end() :]
        )

    sanitized_body = sanitize_markdown_html(body_inner)
    closing = "\n</html>\n" if "</html>" in after_body.lower() else ""
    return f"{before_body}<body>{sanitized_body}</body>{closing}"

