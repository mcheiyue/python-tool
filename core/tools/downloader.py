"""上游官方包下载器（B 链路）：流式下载 + sha256 校验 + 取消/重试。

零第三方依赖（urllib.request）。全部失败路径通过注入 fetch 替身在测试中覆盖，
不打真实网络。
"""
import hashlib
import os
import re
from typing import Optional
import urllib.error
import urllib.parse
import urllib.request

_USER_AGENT = "OfficeToolkit/1.0 (external tool downloader)"
_CHUNK_SIZE = 1 << 18
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def normalize_sha256(digest) -> Optional[str]:
    """校验并规范化 64 位十六进制 SHA-256 摘要；无效或缺失返回 None。"""
    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
        return None
    return digest.lower()


def is_valid_sha256(digest) -> bool:
    """判断是否为合法的 64 位十六进制 SHA-256 摘要。"""
    return normalize_sha256(digest) is not None


class DownloadError(Exception):
    """下载或校验失败。

    message 面向最终用户可直接展示；retryable 标记网络类临时失败（可重试），
    HTTP 4xx/4xx 与 hash 不符属确定性失败，重试无益。
    """

    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = retryable


def validate_download_url(url: str) -> str:
    """校验下载 URL：仅允许带非空主机名的 https:// URL。

    不满足时抛出不可重试的 DownloadError，防止 file:// 本地文件读取或
    http:// 明文降级等 SSRF/协议滥用风险。
    """
    if not isinstance(url, str) or not url.strip():
        raise DownloadError(
            "无效的下载 URL（仅允许非空 https:// URL）",
            retryable=False,
        )
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError as e:
        raise DownloadError(f"无效的下载 URL：{e}", retryable=False) from e

    if parsed.scheme.lower() != "https":
        scheme_desc = parsed.scheme or "空"
        raise DownloadError(
            f"不支持的下载协议：{scheme_desc}（仅允许 https://）",
            retryable=False,
        )
    if not parsed.hostname:
        raise DownloadError(
            "无效的下载 URL：缺少主机名",
            retryable=False,
        )
    return url


class _HTTPSOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """仅允许重定向至合法 https:// 目标，防止跨协议降级或重定向至 file://。"""

    def http_error_302(self, req, fp, code, msg, headers):
        location = (
            headers.get("location")
            or headers.get("Location")
            or headers.get("uri")
            or headers.get("URI")
        )
        if location:
            raw_location = location.strip()
            try:
                parsed_raw = urllib.parse.urlparse(raw_location)
            except ValueError as e:
                if fp is not None:
                    fp.close()
                raise DownloadError(f"无效的重定向 URL：{e}", retryable=False) from e
            target = (
                raw_location
                if parsed_raw.scheme
                else urllib.parse.urljoin(req.full_url, raw_location)
            )
            try:
                validate_download_url(target)
            except DownloadError:
                if fp is not None:
                    fp.close()
                raise
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            validate_download_url(newurl)
        except DownloadError:
            if fp is not None:
                fp.close()
            raise
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _build_https_opener() -> urllib.request.OpenerDirector:
    """构造仅注册 HTTPS 协议处理器与安全重定向处理器的 OpenerDirector。"""
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPSHandler())
    opener.add_handler(_HTTPSOnlyRedirectHandler())
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    return opener


def default_fetch(url: str, timeout: float):
    """默认传输：仅允许 https:// 的受限 urllib OpenerDirector。测试注入替身。"""
    validate_download_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    opener = _build_https_opener()
    return opener.open(req, timeout=timeout)


def sha256_file(path: str) -> str:
    """分块计算文件 sha256，返回小写十六进制（调用方按此格式比对 manifest）。"""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Downloader:
    """单文件流式下载器。下载中先写 <dest>.part，成功后原子替换。"""

    def __init__(self, fetch=default_fetch, chunk_size=_CHUNK_SIZE):
        self._fetch = fetch
        self._chunk_size = chunk_size

    def download(self, url, dest_path, expected_sha256=None,
                 on_progress=None, should_cancel=None, timeout=30, retries=1):
        """下载 url 到 dest_path 并校验 sha256，返回 dest_path。

        :param on_progress: (downloaded_bytes, total_bytes_or_None) 回调，在下载线程调用
        :param should_cancel: 返回真值时中止下载并抛 DownloadError("下载已取消")
        :raises DownloadError: 非法 URL/缺少或无效 sha256/网络错误（重试耗尽）/HTTP 错误/hash 不符/被取消
        """
        validate_download_url(url)

        expected = normalize_sha256(expected_sha256)
        if not expected:
            raise DownloadError(
                "缺少或无效的 sha256 校验值（需要 64 位十六进制摘要）",
                retryable=False,
            )

        part_path = dest_path + ".part"
        attempts = retries + 1

        for attempt in range(1, attempts + 1):
            try:
                self._download_once(
                    url, part_path, expected,
                    on_progress, should_cancel, timeout,
                )
                os.replace(part_path, dest_path)
                return dest_path
            except DownloadError as e:
                self._remove(part_path)
                if e.retryable and attempt < attempts:
                    continue
                raise
        raise DownloadError("下载失败：重试次数耗尽", retryable=False)

    def _download_once(self, url, part_path, expected_sha256,
                       on_progress, should_cancel, timeout):
        validate_download_url(url)

        expected = normalize_sha256(expected_sha256)
        if not expected:
            raise DownloadError(
                "缺少或无效的 sha256 校验值（需要 64 位十六进制摘要）",
                retryable=False,
            )

        digest = hashlib.sha256()
        downloaded = 0

        try:
            response = self._fetch(url, timeout)
        except DownloadError:
            raise
        except urllib.error.HTTPError as e:
            raise DownloadError(
                f"服务器返回 HTTP {e.code}（URL 可能失效，需更新 manifest）",
                retryable=False,
            ) from e
        except Exception as e:
            raise DownloadError(f"无法连接：{e}", retryable=True) from e

        with open(part_path, "wb") as f:
            try:
                status = getattr(response, "status", None)
                if status is None:
                    status = response.getcode()
                if status is not None and int(status) >= 400:
                    raise DownloadError(f"服务器返回 HTTP {status}", retryable=False)

                total = self._content_length(response)
                while True:
                    if should_cancel is not None and should_cancel():
                        raise DownloadError("下载已取消")
                    chunk = response.read(self._chunk_size)
                    if not chunk:
                        break
                    f.write(chunk)
                    digest.update(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total)
            finally:
                close = getattr(response, "close", None)
                if close is not None:
                    close()

        if digest.hexdigest().lower() != expected:
            raise DownloadError(
                "sha256 校验失败（文件损坏或 manifest 需更新）", retryable=False
            )

    @staticmethod
    def _content_length(response):
        headers = getattr(response, "headers", None)
        if headers is None:
            return None
        try:
            return int(headers.get("Content-Length") or 0) or None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _remove(path):
        try:
            os.remove(path)
        except OSError:
            pass
