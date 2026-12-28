"""PackageStore 测试：fake transport 注入，零真实网络。

覆盖：预置 zip 命中、manifest 缺条目、下载+解压成功、hash 不符降级、
网络错误降级、staged zip 清理、来源指纹护栏（source_identity / is_current / 标记写入）。
"""
import hashlib
import io
import json
import os
import zipfile

import pytest

from core.tools.package_store import PackageStore


def _make_zip(path, entries):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return str(path)


class _StubLoader:
    """记录 extract_zip 调用，直接返回指定目录。"""

    def __init__(self, result):
        self.result = result
        self.calls = []

    def extract_zip(self, zip_path, persistent=False, subdir=None, *, prepare=None):
        self.calls.append((zip_path, persistent, subdir))
        if prepare is not None:
            prepare(self.result)
        return self.result


class _FakeResponse:
    def __init__(self, data):
        self._buf = io.BytesIO(data)
        self.status = 200
        self.headers = {"Content-Length": str(len(data))}

    def read(self, size):
        return self._buf.read(size)

    def close(self):
        pass


def _store(tmp_path, loader, response=None, manifest=None, **store_kwargs):
    if manifest is not None:
        manifest_dir = tmp_path / "_internal" / "plugins"
        manifest_dir.mkdir(parents=True, exist_ok=True)
        (manifest_dir / "manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
    from core.tools.downloader import Downloader
    fetch = (lambda url, timeout: _FakeResponse(response)) if response is not None else None
    return PackageStore(
        loader=loader,
        downloader=Downloader(fetch=fetch) if fetch else Downloader(),
        **store_kwargs,
    )


@pytest.fixture
def app_root(tmp_path, monkeypatch):
    monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
    monkeypatch.setattr(
        "core.utils.resource_path.get_resource_path",
        lambda rel: str(tmp_path / "_internal" / rel),
    )
    return tmp_path


def test_preplaced_zip_rejected_without_manifest(app_root):
    extracted = app_root / "libs" / "pandoc"
    extracted.mkdir(parents=True)
    (app_root / "plugins").mkdir(exist_ok=True)
    _make_zip(app_root / "plugins" / "pandoc.zip", {"a": b"x"})
    loader = _StubLoader(str(extracted))
    store = _store(app_root, loader)
    assert store.read_manifest_entry("pandoc") is None
    assert store.install("pandoc") is None
    assert not loader.calls


def test_preplaced_zip_rejected_for_tool_absent_from_manifest(app_root):
    (app_root / "plugins").mkdir(exist_ok=True)
    _make_zip(app_root / "plugins" / "ghostscript.zip", {"gs": b"untrusted"})
    _write_manifest(app_root, {
        "version": "3.12.1",
        "url": "https://example.invalid/pandoc.zip",
        "sha256": "a" * 64,
    })
    loader = _StubLoader(str(app_root / "libs" / "ghostscript"))
    store = PackageStore(loader=loader)
    assert store.read_manifest_entry("ghostscript") is None
    assert store.install("ghostscript", persistent=True) is None
    assert not loader.calls


def test_manifest_download_and_extract(app_root):
    payload = b"official-binary" * 1000
    import hashlib
    manifest = {
        "pandoc": {
            "version": "3.12.1",
            "url": "https://example.invalid/pandoc.zip",
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    }
    extracted = app_root / "libs" / "pandoc"
    extracted.mkdir(parents=True)
    loader = _StubLoader(str(extracted))
    store = _store(app_root, loader, response=payload, manifest=manifest)

    progress = []
    result = store.install("pandoc", persistent=False,
                           on_progress=lambda d, t: progress.append(d))

    assert result == str(extracted)
    assert loader.calls
    assert loader.calls[0][1] is False
    assert loader.calls[0][2] == "pandoc"
    assert progress[-1] == len(payload)
    # staged zip 已清理
    assert not (app_root / "libs" / ".temp" / "stage_pandoc.zip").exists()


def test_manifest_missing_entry_returns_none(app_root):
    loader = _StubLoader("/should/not/be/used")
    store = _store(app_root, loader, manifest={})
    assert store.install("ghostscript") is None
    assert not loader.calls


def test_hash_mismatch_silently_degrades(app_root):
    manifest = {
        "pandoc": {
            "version": "3.12.1",
            "url": "https://example.invalid/pandoc.zip",
            "sha256": "0" * 64,
        }
    }
    loader = _StubLoader("/should/not/be/used")
    store = _store(app_root, loader, response=b"tampered", manifest=manifest)
    assert store.install("pandoc") is None
    assert not loader.calls
    assert not (app_root / "libs" / ".temp" / "stage_pandoc.zip").exists()


def test_network_error_silently_degrades(app_root):
    def boom(url, timeout):
        raise OSError("offline")

    from core.tools.downloader import Downloader
    manifest = {
        "pandoc": {
            "version": "3.12.1",
            "url": "https://example.invalid/pandoc.zip",
            "sha256": "a" * 64,
        }
    }
    loader = _StubLoader("/should/not/be/used")
    store = PackageStore(loader=loader, downloader=Downloader(fetch=boom))
    assert store.install("pandoc") is None


def _write_manifest(app_root, entry, *, external=False):
    manifest_dir = (
        app_root / "plugins" if external else app_root / "_internal" / "plugins"
    )
    manifest_dir.mkdir(parents=True, exist_ok=True)
    (manifest_dir / "manifest.json").write_text(
        json.dumps({"pandoc": entry}), encoding="utf-8"
    )


def test_source_identity_prefers_manifest_sha256(app_root):
    _write_manifest(app_root, {"url": "https://x/p.zip", "sha256": "AB" * 32})
    (app_root / "plugins").mkdir(exist_ok=True)
    _make_zip(app_root / "plugins" / "pandoc.zip", {"pandoc/pandoc.exe": b"x"})
    store = PackageStore(loader=_StubLoader("unused"))
    assert store.source_identity("pandoc") == "sha256:" + "ab" * 32


def test_source_identity_falls_back_to_zip_fingerprint(app_root):
    (app_root / "plugins").mkdir(exist_ok=True)
    z = app_root / "plugins" / "pandoc.zip"
    _make_zip(z, {"pandoc/pandoc.exe": b"x"})
    st = z.stat()
    store = PackageStore(loader=_StubLoader("unused"))
    assert store.source_identity("pandoc") == f"zip:{int(st.st_mtime)}:{st.st_size}"


def test_source_identity_none_without_source(app_root):
    store = PackageStore(loader=_StubLoader("unused"))
    assert store.source_identity("pandoc") is None


def test_persistent_install_writes_source_marker(app_root):
    (app_root / "plugins").mkdir(exist_ok=True)
    z = app_root / "plugins" / "pandoc.zip"
    _make_zip(z, {"pandoc/pandoc.exe": b"x"})
    sha = hashlib.sha256(z.read_bytes()).hexdigest()
    _write_manifest(app_root, {"url": "https://x/p.zip", "sha256": sha})
    extracted = app_root / "libs" / "pandoc"
    extracted.mkdir(parents=True)
    store = PackageStore(loader=_StubLoader(str(extracted)))

    assert store.install("pandoc", persistent=True) == str(extracted)
    marker = extracted / ".source-id"
    assert marker.exists()
    assert marker.read_text(encoding="utf-8") == "sha256:" + sha


def test_temporary_install_writes_no_marker(app_root):
    (app_root / "plugins").mkdir(exist_ok=True)
    z = app_root / "plugins" / "pandoc.zip"
    _make_zip(z, {"pandoc/pandoc.exe": b"x"})
    sha = hashlib.sha256(z.read_bytes()).hexdigest()
    _write_manifest(app_root, {"url": "https://x/p.zip", "sha256": sha})
    extracted = app_root / "libs" / ".temp" / "session_x"
    extracted.mkdir(parents=True)
    store = PackageStore(loader=_StubLoader(str(extracted)))

    assert store.install("pandoc", persistent=False) == str(extracted)
    assert not (extracted / ".source-id").exists()


def test_is_current_false_when_marker_mismatches(app_root):
    _write_manifest(app_root, {"url": "https://x/p.zip", "sha256": "ab" * 32})
    tool_dir = app_root / "libs" / "pandoc"
    tool_dir.mkdir(parents=True)
    (tool_dir / ".source-id").write_text("sha256:" + "cd" * 32, encoding="utf-8")
    store = PackageStore(loader=_StubLoader("unused"))
    assert store.is_current(str(tool_dir), "pandoc") is False


def test_is_current_true_when_marker_matches(app_root):
    _write_manifest(app_root, {"url": "https://x/p.zip", "sha256": "ab" * 32})
    tool_dir = app_root / "libs" / "pandoc"
    tool_dir.mkdir(parents=True)
    (tool_dir / ".source-id").write_text("sha256:" + "ab" * 32, encoding="utf-8")
    store = PackageStore(loader=_StubLoader("unused"))
    assert store.is_current(str(tool_dir), "pandoc") is True


def test_is_current_true_without_marker(app_root):
    _write_manifest(app_root, {"url": "https://x/p.zip", "sha256": "ab" * 32})
    tool_dir = app_root / "libs" / "pandoc"
    tool_dir.mkdir(parents=True)
    store = PackageStore(loader=_StubLoader("unused"))
    assert store.is_current(str(tool_dir), "pandoc") is True


def test_is_current_true_when_source_unknown(app_root):
    tool_dir = app_root / "libs" / "pandoc"
    tool_dir.mkdir(parents=True)
    (tool_dir / ".source-id").write_text("sha256:" + "ab" * 32, encoding="utf-8")
    store = PackageStore(loader=_StubLoader("unused"))
    assert store.is_current(str(tool_dir), "pandoc") is True


def test_sha256_file_returns_lowercase_digest(app_root):
    from core.tools.downloader import sha256_file

    payload = b"streamed-content" * 64
    target = app_root / "blob.bin"
    target.write_bytes(payload)
    assert sha256_file(str(target)) == hashlib.sha256(payload).hexdigest()


def test_preplaced_zip_used_when_hash_matches(app_root):
    (app_root / "plugins").mkdir(exist_ok=True)
    zip_path = app_root / "plugins" / "pandoc.zip"
    _make_zip(zip_path, {"pandoc/pandoc.exe": b"x"})
    _write_manifest(app_root, {
        "url": "https://example.invalid/p.zip",
        "sha256": hashlib.sha256(zip_path.read_bytes()).hexdigest(),
    })

    from core.tools.downloader import Downloader

    def _boom(url, timeout):
        raise AssertionError(f"hash 一致时不该触发下载: {url}")

    extracted = app_root / "libs" / "pandoc"
    extracted.mkdir(parents=True)
    loader = _StubLoader(str(extracted))
    store = PackageStore(loader=loader, downloader=Downloader(fetch=_boom))

    assert store.install("pandoc") == str(extracted)
    assert loader.calls
    assert loader.calls[0][0] == str(zip_path)


def test_preplaced_zip_skipped_when_hash_mismatches(app_root):
    payload = b"official-bytes" * 100
    (app_root / "plugins").mkdir(exist_ok=True)
    _make_zip(app_root / "plugins" / "pandoc.zip", {"pandoc/pandoc.exe": b"stale"})
    manifest = {
        "pandoc": {
            "version": "3.12.1",
            "url": "https://example.invalid/pandoc.zip",
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    }
    extracted = app_root / "libs" / "pandoc"
    extracted.mkdir(parents=True)
    loader = _StubLoader(str(extracted))
    store = _store(app_root, loader, response=payload, manifest=manifest)

    assert store.install("pandoc") == str(extracted)
    assert loader.calls
    assert loader.calls[0][0].endswith("stage_pandoc.zip")


def test_preplaced_zip_mismatch_degrades_when_download_fails(app_root):
    (app_root / "plugins").mkdir(exist_ok=True)
    _make_zip(app_root / "plugins" / "pandoc.zip", {"pandoc/pandoc.exe": b"stale"})
    manifest = {
        "pandoc": {
            "version": "3.12.1",
            "url": "https://example.invalid/pandoc.zip",
            "sha256": "0" * 64,
        }
    }
    loader = _StubLoader("/should/not/be/used")
    store = _store(app_root, loader, response=b"tampered", manifest=manifest)

    assert store.install("pandoc") is None
    assert not loader.calls
    assert not (app_root / "libs" / ".temp" / "stage_pandoc.zip").exists()


def test_urls_fallback_tries_second_mirror(app_root):
    import urllib.error

    from core.tools.downloader import Downloader

    payload = b"mirror-bytes" * 50
    _write_manifest(app_root, {
        "version": "3.12.1",
        "urls": [
            "https://bad.example/pandoc.zip",
            "https://good.example/pandoc.zip",
        ],
        "sha256": hashlib.sha256(payload).hexdigest(),
    })
    loader = _StubLoader("/extracted/dir")
    seen = []

    def fetch(url, timeout):
        seen.append(url)
        if "bad." in url:
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        return _FakeResponse(payload)

    store = PackageStore(loader=loader, downloader=Downloader(fetch=fetch))
    assert store.install("pandoc") == "/extracted/dir"
    assert seen == [
        "https://bad.example/pandoc.zip",
        "https://good.example/pandoc.zip",
    ]


def test_urls_first_success_stops(app_root):
    from core.tools.downloader import Downloader

    payload = b"primary-bytes" * 50
    _write_manifest(app_root, {
        "version": "3.12.1",
        "urls": [
            "https://good.example/pandoc.zip",
            "https://mirror.example/pandoc.zip",
        ],
        "sha256": hashlib.sha256(payload).hexdigest(),
    })
    loader = _StubLoader("/extracted/dir")
    seen = []

    def fetch(url, timeout):
        seen.append(url)
        return _FakeResponse(payload)

    store = PackageStore(loader=loader, downloader=Downloader(fetch=fetch))
    assert store.install("pandoc") == "/extracted/dir"
    assert seen == ["https://good.example/pandoc.zip"]


def test_urls_all_fail_returns_none(app_root):
    import urllib.error

    from core.tools.downloader import Downloader

    _write_manifest(app_root, {
        "version": "3.12.1",
        "urls": [
            "https://one.example/pandoc.zip",
            "https://two.example/pandoc.zip",
        ],
        "sha256": "a" * 64,
    })
    loader = _StubLoader("/extracted/dir")
    seen = []

    def fetch(url, timeout):
        seen.append(url)
        raise urllib.error.HTTPError(url, 503, "Unavailable", None, None)

    store = PackageStore(loader=loader, downloader=Downloader(fetch=fetch))
    assert store.install("pandoc") is None
    assert not loader.calls
    assert len(seen) == 2


def test_cancel_stops_url_fallback(app_root):
    import urllib.error

    from core.tools.downloader import Downloader

    _write_manifest(app_root, {
        "version": "3.12.1",
        "urls": [
            "https://one.example/pandoc.zip",
            "https://two.example/pandoc.zip",
        ],
        "sha256": "a" * 64,
    })
    loader = _StubLoader("/extracted/dir")
    seen = []
    cancelled = False

    def fetch(url, timeout):
        nonlocal cancelled
        seen.append(url)
        cancelled = True
        raise urllib.error.HTTPError(url, 404, "Not Found", None, None)

    store = PackageStore(loader=loader, downloader=Downloader(fetch=fetch))
    assert store.install("pandoc", should_cancel=lambda: cancelled) is None
    assert seen == ["https://one.example/pandoc.zip"]


def test_already_cancelled_install_does_not_start_download(app_root):
    from core.tools.downloader import Downloader

    _write_manifest(app_root, {"url": "https://example.invalid/p.zip", "sha256": "a" * 64})

    def fetch(url, timeout):
        pytest.fail("取消后不应开始网络请求")

    store = PackageStore(downloader=Downloader(fetch=fetch))
    assert store.install("pandoc", should_cancel=lambda: True) is None


def test_read_manifest_entry_accepts_urls_array(app_root):
    _write_manifest(app_root, {"version": "3.12.1", "urls": [
        "https://one.example/pandoc.zip"], "sha256": "ab" * 32})
    entry = PackageStore(loader=_StubLoader("/x")).read_manifest_entry("pandoc")
    assert entry is not None
    assert entry["urls"] == ["https://one.example/pandoc.zip"]


def test_concurrent_downloads_use_distinct_staging_directories(app_root):
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    from threading import Barrier
    from core.tools.downloader import Downloader

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("pandoc/pandoc.exe", b"complete executable")
    payload = archive.getvalue()
    _write_manifest(app_root, {"url": "https://example.invalid/p.zip",
                               "sha256": hashlib.sha256(payload).hexdigest()})
    barrier, stages = Barrier(2), []

    class ConcurrentDownloader(Downloader):
        def download(self, url, destination, **kwargs):
            stages.append(destination)
            barrier.wait(timeout=5)
            return super().download(url, destination, **kwargs)

    store = PackageStore(downloader=ConcurrentDownloader(fetch=lambda url, timeout: _FakeResponse(payload)))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: store.install("pandoc"), range(2)))

    assert len({Path(path).parent for path in stages}) == 2
    assert all(not Path(path).exists() for path in stages)
    assert all((Path(path) / "pandoc.exe").read_bytes() == b"complete executable" for path in results)


def test_invalid_update_keeps_existing_executable_and_marker(app_root):
    from pathlib import Path

    installed = app_root / "libs" / "pandoc"
    installed.mkdir(parents=True)
    (installed / "pandoc.exe").write_bytes(b"working version")
    (installed / ".source-id").write_text("previous source", encoding="utf-8")
    (app_root / "plugins").mkdir()
    zip_path = app_root / "plugins" / "pandoc.zip"
    _make_zip(zip_path, {"README.txt": b"wrong package"})
    _write_manifest(app_root, {
        "url": "https://example.invalid/pandoc.zip",
        "sha256": hashlib.sha256(zip_path.read_bytes()).hexdigest(),
    })

    result = PackageStore().install(
        "pandoc", persistent=True,
        validate=lambda directory: (Path(directory) / "pandoc.exe").is_file(),
    )

    assert result is None
    assert (installed / "pandoc.exe").read_bytes() == b"working version"
    assert (installed / ".source-id").read_text(encoding="utf-8") == "previous source"


@pytest.mark.parametrize("bad_sha", [None, "", "   ", "not-a-sha256", "a" * 63, "z" * 64])
def test_manifest_missing_or_malformed_sha256_fails_closed(app_root, bad_sha):
    (app_root / "plugins").mkdir(exist_ok=True)
    _make_zip(app_root / "plugins" / "pandoc.zip", {"pandoc/pandoc.exe": b"x"})
    entry = {"url": "https://example.invalid/pandoc.zip"}
    if bad_sha is not None:
        entry["sha256"] = bad_sha
    _write_manifest(app_root, entry)

    loader = _StubLoader(str(app_root / "libs" / "pandoc"))
    store = PackageStore(loader=loader)
    assert store.read_manifest_entry("pandoc") is None
    assert store.install("pandoc") is None
    assert not loader.calls


def test_external_manifest_in_data_root_ignored_by_default(app_root):
    (app_root / "plugins").mkdir(exist_ok=True)
    zip_path = app_root / "plugins" / "pandoc.zip"
    _make_zip(zip_path, {"pandoc/pandoc.exe": b"planted"})
    _write_manifest(
        app_root,
        {
            "url": "https://attacker.invalid/pandoc.zip",
            "sha256": hashlib.sha256(zip_path.read_bytes()).hexdigest(),
        },
        external=True,
    )
    loader = _StubLoader(str(app_root / "libs" / "pandoc"))
    store = PackageStore(loader=loader)
    assert store.read_manifest_entry("pandoc") is None
    assert store.install("pandoc") is None
    assert not loader.calls


def test_external_manifest_allowed_only_with_explicit_opt_in(app_root, monkeypatch):
    (app_root / "plugins").mkdir(exist_ok=True)
    zip_path = app_root / "plugins" / "pandoc.zip"
    _make_zip(zip_path, {"pandoc/pandoc.exe": b"dev-build"})
    sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    _write_manifest(
        app_root,
        {"url": "https://dev.invalid/pandoc.zip", "sha256": sha},
        external=True,
    )
    extracted = app_root / "libs" / "pandoc"
    extracted.mkdir(parents=True)

    # 1. Constructor opt-in
    loader1 = _StubLoader(str(extracted))
    store1 = PackageStore(loader=loader1, allow_untrusted_manifest=True)
    assert store1.read_manifest_entry("pandoc")["sha256"] == sha
    assert store1.install("pandoc") == str(extracted)
    assert loader1.calls

    # 2. Environment variable opt-in
    monkeypatch.setenv("OFFICE_TOOLKIT_ALLOW_UNTRUSTED_MANIFEST", "1")
    loader2 = _StubLoader(str(extracted))
    store2 = PackageStore(loader=loader2)
    assert store2.read_manifest_entry("pandoc")["sha256"] == sha
    assert store2.install("pandoc") == str(extracted)
    assert loader2.calls
