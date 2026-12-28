"""下载器测试：fake transport 注入，零真实网络。

覆盖 happy path（流式+进度+hash 通过）、四类失败（HTTP 4xx、网络错误重试、
hash 不符、取消）与部分文件清理。
"""
import hashlib
import io

import pytest

from core.tools.downloader import DownloadError, Downloader

DATA = b"fake-pandoc-binary-content" * 4096
GOOD_SHA = hashlib.sha256(DATA).hexdigest()


class _FakeResponse:
    def __init__(self, data, status=200, headers=None, fail_after=None):
        self._buf = io.BytesIO(data)
        self.status = status
        self.headers = headers if headers is not None else {
            "Content-Length": str(len(data))
        }
        self._fail_after = fail_after
        self.closed = False

    def read(self, size):
        if self._fail_after is not None:
            if self._fail_after <= 0:
                raise OSError("connection reset")
            self._fail_after -= size
        return self._buf.read(size)

    def close(self):
        self.closed = True


def _fetcher(response):
    def fetch(url, timeout):
        return response
    return fetch


def test_download_verifies_and_reports_progress(tmp_path):
    resp = _FakeResponse(DATA)
    dl = Downloader(fetch=_fetcher(resp))
    dest = tmp_path / "tool.zip"
    seen = []
    result = dl.download(
        "https://example.invalid/tool.zip", str(dest),
        expected_sha256=GOOD_SHA,
        on_progress=lambda d, t: seen.append((d, t)),
    )
    assert result == str(dest)
    assert dest.read_bytes() == DATA
    assert not (tmp_path / "tool.zip.part").exists()
    assert seen[-1][0] == len(DATA)
    assert seen[0][1] == len(DATA)
    assert resp.closed is True


def test_http_error_not_retried(tmp_path):
    resp = _FakeResponse(b"not found", status=404)
    dl = Downloader(fetch=_fetcher(resp))
    with pytest.raises(DownloadError, match="HTTP 404"):
        dl.download(
            "https://example.invalid/x.zip", str(tmp_path / "x.zip"),
            expected_sha256=GOOD_SHA,
        )
    assert not (tmp_path / "x.zip.part").exists()


def test_network_error_retries_then_fails(tmp_path):
    calls = []

    def flaky(url, timeout):
        calls.append(url)
        raise OSError("connection refused")

    dl = Downloader(fetch=flaky, chunk_size=1024)
    with pytest.raises(DownloadError, match="无法连接"):
        dl.download(
            "https://example.invalid/x.zip", str(tmp_path / "x.zip"),
            expected_sha256=GOOD_SHA,
            retries=1,
        )
    assert len(calls) == 2  # 初次 + 1 次重试
    assert not (tmp_path / "x.zip.part").exists()


def test_hash_mismatch_rejected(tmp_path):
    resp = _FakeResponse(b"tampered-content")
    dl = Downloader(fetch=_fetcher(resp))
    with pytest.raises(DownloadError, match="sha256"):
        dl.download("https://example.invalid/x.zip", str(tmp_path / "x.zip"),
                    expected_sha256=GOOD_SHA)
    assert not (tmp_path / "x.zip.part").exists()


def test_cancel_midway_cleans_partial(tmp_path):
    resp = _FakeResponse(DATA)
    dl = Downloader(fetch=_fetcher(resp), chunk_size=1024)
    with pytest.raises(DownloadError, match="取消"):
        dl.download("https://example.invalid/x.zip", str(tmp_path / "x.zip"),
                    expected_sha256=GOOD_SHA,
                    should_cancel=lambda: True)
    assert not (tmp_path / "x.zip.part").exists()


def test_http_error_from_urlopen_raises_http_error(tmp_path):
    import urllib.error

    def raising(url, timeout):
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)

    dl = Downloader(fetch=raising)
    with pytest.raises(DownloadError, match="HTTP 403"):
        dl.download(
            "https://example.invalid/x.zip", str(tmp_path / "x.zip"),
            expected_sha256=GOOD_SHA,
        )


@pytest.mark.parametrize(
    "bad_hash",
    [None, "", "   ", "not-a-sha256", "a" * 63, "a" * 65, "g" * 64, 12345],
)
def test_missing_or_malformed_sha256_fails_closed_before_fetch(tmp_path, bad_hash):
    called = []

    def unexpected_fetch(url, timeout):
        called.append(url)
        return _FakeResponse(DATA)

    dl = Downloader(fetch=unexpected_fetch)
    dest = tmp_path / "tool.zip"
    with pytest.raises(DownloadError, match="sha256") as exc_info:
        dl.download(
            "https://example.invalid/tool.zip", str(dest),
            expected_sha256=bad_hash,
            retries=2,
        )
    assert exc_info.value.retryable is False
    assert called == []
    assert not dest.exists()
    assert not (tmp_path / "tool.zip.part").exists()


@pytest.mark.parametrize("bad_hash", [None, "", "not-a-sha256"])
def test_download_once_also_rejects_missing_or_malformed_sha256(tmp_path, bad_hash):
    called = []

    def unexpected_fetch(url, timeout):
        called.append(url)
        return _FakeResponse(DATA)

    dl = Downloader(fetch=unexpected_fetch)
    part = tmp_path / "tool.zip.part"
    with pytest.raises(DownloadError, match="sha256") as exc_info:
        dl._download_once(
            "https://example.invalid/tool.zip", str(part),
            bad_hash, None, None, 10,
        )
    assert exc_info.value.retryable is False
    assert called == []
    assert not part.exists()


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "file:///C:/Windows/win.ini",
        "http://example.invalid/tool.zip",
        "ftp://example.invalid/tool.zip",
        "https:///tool.zip",
        "https://",
        "https://:443/tool.zip",
        "https://user@/tool.zip",
        "",
        "   ",
        None,
    ],
)
def test_disallowed_url_scheme_or_missing_host_rejected_without_retry(tmp_path, bad_url):
    called = []

    def unexpected_fetch(url, timeout):
        called.append(url)
        return _FakeResponse(DATA)

    dl = Downloader(fetch=unexpected_fetch)
    dest = tmp_path / "tool.zip"
    with pytest.raises(DownloadError) as exc_info:
        dl.download(
            bad_url, str(dest),
            expected_sha256=GOOD_SHA,
            retries=2,
        )
    assert exc_info.value.retryable is False
    assert called == []
    assert not dest.exists()
    assert not (tmp_path / "tool.zip.part").exists()


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "http://example.invalid/tool.zip",
        "ftp://example.invalid/tool.zip",
        "https:///missing-host.zip",
    ],
)
def test_download_once_rejects_disallowed_url_before_fetch(tmp_path, bad_url):
    called = []

    def unexpected_fetch(url, timeout):
        called.append(url)
        return _FakeResponse(DATA)

    dl = Downloader(fetch=unexpected_fetch)
    part = tmp_path / "tool.zip.part"
    with pytest.raises(DownloadError) as exc_info:
        dl._download_once(bad_url, str(part), GOOD_SHA, None, None, 10)
    assert exc_info.value.retryable is False
    assert called == []
    assert not part.exists()


def test_default_fetch_rejects_file_uri_and_does_not_create_dest(tmp_path):
    canary_src = tmp_path / "canary_src.txt"
    canary_dest = tmp_path / "canary_dest.txt"
    canary_src.write_text("INERT_CANARY_FILE_SCHEME_MARKER", encoding="utf-8")

    with pytest.raises(DownloadError) as exc_info:
        Downloader().download(
            canary_src.as_uri(), str(canary_dest),
            expected_sha256=GOOD_SHA,
            retries=1,
        )
    assert exc_info.value.retryable is False
    assert not canary_dest.exists()
    assert not (tmp_path / "canary_dest.txt.part").exists()


def test_https_opener_only_registers_https_protocol_handler():
    from core.tools.downloader import _build_https_opener

    opener = _build_https_opener()
    assert list(opener.handle_open.keys()) == ["https"]


@pytest.mark.parametrize(
    "redirect_target",
    [
        "http://evil.invalid/tool.zip",
        "file:///etc/passwd",
        "ftp://evil.invalid/tool.zip",
        "https:///missing-host.zip",
    ],
)
def test_default_fetch_rejects_non_https_or_hostless_redirects(monkeypatch, redirect_target):
    import http.client
    import urllib.request
    import urllib.response

    from core.tools.downloader import default_fetch

    seen_urls = []

    def fake_https_open(self, req):
        seen_urls.append(req.full_url)
        headers = http.client.parse_headers(
            io.BytesIO(f"Location: {redirect_target}\r\n\r\n".encode("iso-8859-1"))
        )
        resp = urllib.response.addinfourl(
            io.BytesIO(b""), headers, req.full_url, code=302,
        )
        resp.msg = "Found"
        return resp

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", fake_https_open)

    with pytest.raises(DownloadError) as exc_info:
        default_fetch("https://example.invalid/tool.zip", timeout=5)
    assert exc_info.value.retryable is False
    assert seen_urls == ["https://example.invalid/tool.zip"]


def test_downloader_does_not_retry_rejected_redirect(monkeypatch, tmp_path):
    import http.client
    import urllib.request
    import urllib.response

    seen_urls = []

    def fake_https_open(self, req):
        seen_urls.append(req.full_url)
        headers = http.client.parse_headers(
            io.BytesIO(b"Location: http://downgrade.invalid/tool.zip\r\n\r\n")
        )
        resp = urllib.response.addinfourl(
            io.BytesIO(b""), headers, req.full_url, code=302,
        )
        resp.msg = "Found"
        return resp

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", fake_https_open)

    dest = tmp_path / "tool.zip"
    with pytest.raises(DownloadError) as exc_info:
        Downloader().download(
            "https://example.invalid/tool.zip", str(dest),
            expected_sha256=GOOD_SHA,
            retries=2,
        )
    assert exc_info.value.retryable is False
    assert seen_urls == ["https://example.invalid/tool.zip"]
    assert not dest.exists()
    assert not (tmp_path / "tool.zip.part").exists()


@pytest.mark.parametrize(
    "redirect_location,expected_second_url",
    [
        ("https://cdn.example.invalid/v2/tool.zip", "https://cdn.example.invalid/v2/tool.zip"),
        ("/v2/tool.zip", "https://example.invalid/v2/tool.zip"),
    ],
)
def test_default_fetch_allows_https_and_relative_redirects(
    monkeypatch, redirect_location, expected_second_url,
):
    import http.client
    import urllib.request
    import urllib.response

    from core.tools.downloader import default_fetch

    seen_urls = []

    def fake_https_open(self, req):
        seen_urls.append(req.full_url)
        if len(seen_urls) == 1:
            headers = http.client.parse_headers(
                io.BytesIO(f"Location: {redirect_location}\r\n\r\n".encode("iso-8859-1"))
            )
            resp = urllib.response.addinfourl(
                io.BytesIO(b""), headers, req.full_url, code=302,
            )
            resp.msg = "Found"
            return resp
        headers = http.client.parse_headers(
            io.BytesIO(f"Content-Length: {len(DATA)}\r\n\r\n".encode("iso-8859-1"))
        )
        resp = urllib.response.addinfourl(
            io.BytesIO(DATA), headers, req.full_url, code=200,
        )
        resp.msg = "OK"
        return resp

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", fake_https_open)

    resp = default_fetch("https://example.invalid/tool.zip", timeout=5)
    try:
        assert resp.read() == DATA
    finally:
        resp.close()
    assert seen_urls == ["https://example.invalid/tool.zip", expected_second_url]

