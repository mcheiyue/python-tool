"""zip 安全解压回归测试（B1 建立；.mcy 退役后仅存 zip 侧）。

锁定 _safe_extract_zip/_validate_member_paths 的三类拒绝：
路径穿越（../）、符号链接成员（external_attr S_IFLNK），以及正常 zip 的解压
与持久模式的目录布局契约。
"""
import os
import stat
import zipfile
from pathlib import Path

import pytest

from core.bundles.loader import SecurityError, loader


def _make_zip(path, entries):
    """entries: {name: (bytes, external_attr)}"""
    with zipfile.ZipFile(path, "w") as zf:
        for name, (data, attr) in entries.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = attr
            zf.writestr(info, data)
    return str(path)


def test_zip_path_traversal_rejected(tmp_path):
    z = _make_zip(tmp_path / "evil.zip", {"../escape.txt": (b"x", 0)})
    target = tmp_path / "out"
    target.mkdir()
    with pytest.raises(SecurityError, match="路径穿越"):
        loader.extract_zip(z, persistent=False)


def test_zip_symlink_member_rejected(tmp_path):
    attr = (stat.S_IFLNK | 0o777) << 16
    z = _make_zip(tmp_path / "link.zip", {"pandoc.exe": (b"x", attr)})
    with pytest.raises(SecurityError, match="符号链接"):
        loader.extract_zip(z, persistent=False)


def test_zip_happy_path_extracts(tmp_path, monkeypatch):
    z = _make_zip(
        tmp_path / "ok.zip",
        {
            "pandoc/pandoc.exe": (b"binary", 0),
            "pandoc/README.md": (b"# hi", 0),
        },
    )
    monkeypatch.setattr(
        "core.utils.resource_path.get_app_root", lambda: str(tmp_path)
    )
    result = loader.extract_zip(z, persistent=False)
    # 顶层目录被提升：exe 直接在会话根下（持久模式才能命中 libs/<工具名>/）
    assert os.path.isfile(os.path.join(result, "pandoc.exe"))
    assert result.startswith(str(tmp_path / "libs" / ".temp"))
    session_dir = result
    assert session_dir in loader._temp_dirs


def test_persistent_mode_lands_on_discovery_layout(tmp_path, monkeypatch):
    """持久模式解压后 exe 必须在 libs/<工具名>/ 下——发现链按此布局查找。"""
    z = _make_zip(
        tmp_path / "official.zip",
        {
            "pandoc-3.12.1/pandoc.exe": (b"binary", 0),
            "pandoc-3.12.1/README.md": (b"doc", 0),
        },
    )
    monkeypatch.setattr(
        "core.utils.resource_path.get_app_root", lambda: str(tmp_path)
    )
    result = loader.extract_zip(z, persistent=True, subdir="pandoc")
    assert result == str(tmp_path / "libs" / "pandoc")
    assert os.path.isfile(os.path.join(result, "pandoc.exe"))


def test_failed_extraction_preserves_previous_tool(tmp_path, monkeypatch):
    monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
    installed = tmp_path / "libs" / "pandoc" / "pandoc.exe"
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b"working version")
    archive = _make_zip(tmp_path / "update.zip", {"pandoc.exe": (b"new version", 0)})

    def interrupted(zip_file, destination):
        (Path(destination) / "pandoc.exe").write_bytes(b"partial")
        raise OSError("interrupted extraction")

    monkeypatch.setattr(loader, "_safe_extract_zip", interrupted)

    with pytest.raises(OSError, match="interrupted extraction"):
        loader.extract_zip(archive, persistent=True, subdir="pandoc")

    assert installed.read_bytes() == b"working version"


def test_failed_publish_restores_previous_tool(tmp_path, monkeypatch):
    monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
    installed = tmp_path / "libs" / "pandoc" / "pandoc.exe"
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b"working version")
    archive = _make_zip(tmp_path / "update.zip", {"pandoc.exe": (b"new version", 0)})
    original_replace = os.replace

    def cannot_publish(source, destination):
        if Path(source).name.startswith("session_") and Path(destination) == installed.parent:
            raise PermissionError("publish denied")
        return original_replace(source, destination)

    monkeypatch.setattr(os, "replace", cannot_publish)

    with pytest.raises(PermissionError, match="publish denied"):
        loader.extract_zip(archive, persistent=True, subdir="pandoc")

    assert installed.read_bytes() == b"working version"


def test_stale_cleanup_keeps_live_and_unknown_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
    root = tmp_path / "libs" / ".temp"
    live = root / f"session_{os.getpid()}_active"
    unknown = root / "session_legacy"
    stale = root / "session_999999999_stale"
    for directory in (live, unknown, stale):
        directory.mkdir(parents=True)
        (directory / "resource.dat").write_bytes(b"data")

    loader._clean_stale_temps()

    assert (live / "resource.dat").read_bytes() == b"data"
    assert (unknown / "resource.dat").read_bytes() == b"data"
    assert not stale.exists()


def test_concurrent_extract_zip_preserves_temp_dirs_and_targets(tmp_path, monkeypatch):
    """并发调用 BundleLoader.extract_zip（临时 + 持久模式）不得损坏 _temp_dirs 或目标目录。"""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))

    archives = {}
    for name in ("tool_a", "tool_b", "tool_c", "shared"):
        archives[name] = _make_zip(
            tmp_path / f"{name}.zip",
            {f"{name}-1.0/{name}.bin": (f"payload-{name}".encode("utf-8"), 0)},
        )

    # 3 个不同工具的持久解压 + 2 个同目录持久发布竞争 + 3 个临时解压，共 8 线程并发
    tasks = [
        ("persistent", "tool_a", archives["tool_a"]),
        ("persistent", "tool_b", archives["tool_b"]),
        ("persistent", "tool_c", archives["tool_c"]),
        ("persistent", "shared", archives["shared"]),
        ("persistent", "shared", archives["shared"]),
        ("temp", "tool_a", archives["tool_a"]),
        ("temp", "tool_b", archives["tool_b"]),
        ("temp", "tool_c", archives["tool_c"]),
    ]
    barrier = Barrier(len(tasks))

    def _run(task):
        mode, subdir, archive = task
        barrier.wait(timeout=5)
        if mode == "persistent":
            return mode, subdir, loader.extract_zip(archive, persistent=True, subdir=subdir)
        return mode, subdir, loader.extract_zip(archive, persistent=False)

    temp_results = []
    try:
        with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
            outcomes = list(pool.map(_run, tasks))

        for mode, subdir, extracted in outcomes:
            bin_path = Path(extracted) / f"{subdir}.bin"
            assert bin_path.read_bytes() == f"payload-{subdir}".encode("utf-8")
            if mode == "persistent":
                assert extracted == str(tmp_path / "libs" / subdir)
                assert extracted not in loader._temp_dirs
            else:
                temp_results.append(extracted)
                assert extracted in loader._temp_dirs

        assert len(set(temp_results)) == 3
    finally:
        loader.cleanup()
        for temp_dir in temp_results:
            assert not os.path.exists(temp_dir)


def test_zip_bomb_high_compression_ratio_rejected(tmp_path, monkeypatch):
    """高压缩比全零填充 ZIP（约 1000:1，20 MiB 载荷）必须被拒绝并清理暂存目录。"""
    import hashlib
    import json
    from core.tools.package_store import PackageStore

    monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
    monkeypatch.setattr("core.utils.resource_path.get_data_root", lambda: str(tmp_path))

    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True)
    zip_path = plugins_dir / "testtool.zip"
    uncompressed_bytes = 20 * 1024 * 1024
    with zipfile.ZipFile(
        zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        zf.writestr("testtool/payload.bin", b"\x00" * uncompressed_bytes)

    with pytest.raises(SecurityError, match="压缩比"):
        loader.extract_zip(str(zip_path), persistent=False)

    temp_root = tmp_path / "libs" / ".temp"
    leftovers = list(temp_root.glob("session_*")) if temp_root.exists() else []
    assert leftovers == []

    # 通过 PackageStore.install 验证端到端降级返回 None
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    manifest = {
        "testtool": {
            "version": "1.0.0",
            "url": "https://example.invalid/testtool.zip",
            "sha256": digest,
        }
    }
    (plugins_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    extracted_dir = PackageStore(allow_untrusted_manifest=True).install(
        "testtool", persistent=False
    )
    assert extracted_dir is None


def test_zip_too_many_entries_rejected(tmp_path, monkeypatch):
    """条目数超过上限的 ZIP 必须在解压前被拒绝。"""
    monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
    monkeypatch.setattr("core.utils.resource_path.get_data_root", lambda: str(tmp_path))
    monkeypatch.setattr(loader, "MAX_ZIP_ENTRIES", 50)

    zip_path = tmp_path / "many_entries.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        for idx in range(51):
            zf.writestr(f"tool/f_{idx}.txt", b"a")

    with pytest.raises(SecurityError, match="条目数"):
        loader.extract_zip(str(zip_path), persistent=False)


def test_zip_declared_uncompressed_size_exceeded_rejected(tmp_path, monkeypatch):
    """声明的累计解压体积超过上限时必须在解压前被拒绝。"""
    monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
    monkeypatch.setattr("core.utils.resource_path.get_data_root", lambda: str(tmp_path))
    monkeypatch.setattr(loader, "MAX_ZIP_UNCOMPRESSED_BYTES", 128 * 1024)

    zip_path = tmp_path / "too_large_declared.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("tool/part1.bin", b"A" * (80 * 1024))
        zf.writestr("tool/part2.bin", b"B" * (80 * 1024))

    with pytest.raises(SecurityError, match="声明解压总大小"):
        loader.extract_zip(str(zip_path), persistent=False)


def test_zip_streamed_uncompressed_size_exceeded_rejected(tmp_path, monkeypatch):
    """即使 ZIP 头部声明的 file_size 被伪造偏小，流式解压仍必须在累计写出超限时拒绝。"""
    import io
    import random

    monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
    monkeypatch.setattr("core.utils.resource_path.get_data_root", lambda: str(tmp_path))
    monkeypatch.setattr(loader, "MAX_ZIP_UNCOMPRESSED_BYTES", 128 * 1024)

    rng = random.Random(42)
    payloads = {
        "tool/part1.bin": rng.randbytes(80 * 1024),
        "tool/part2.bin": rng.randbytes(80 * 1024),
    }
    zip_path = tmp_path / "spoofed_header.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in payloads.items():
            zf.writestr(name, data)

    original_infolist = zipfile.ZipFile.infolist

    def spoofed_infolist(self):
        infos = original_infolist(self)
        for info in infos:
            info.file_size = 1
        return infos

    def spoofed_open(self, info, mode="r", pwd=None):
        return io.BytesIO(payloads[info.filename])

    monkeypatch.setattr(zipfile.ZipFile, "infolist", spoofed_infolist)
    monkeypatch.setattr(zipfile.ZipFile, "open", spoofed_open)

    with pytest.raises(SecurityError, match="实际解压总大小"):
        loader.extract_zip(str(zip_path), persistent=False)

    temp_root = tmp_path / "libs" / ".temp"
    leftovers = list(temp_root.glob("session_*")) if temp_root.exists() else []
    assert leftovers == []


def test_zip_normal_multifile_bundle_extracts_cleanly(tmp_path, monkeypatch):
    """正常多文件 bundle（含子目录、小型高压缩比文本与可执行权限位）应正常解压且剥离特殊权限位。"""
    monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
    monkeypatch.setattr("core.utils.resource_path.get_data_root", lambda: str(tmp_path))

    zip_path = tmp_path / "normal_bundle.zip"
    with zipfile.ZipFile(
        zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        zf.writestr("mytool-1.0/bin/", b"")
        exe_info = zipfile.ZipInfo("mytool-1.0/bin/mytool")
        # 带 setuid 位与可执行位，验证特殊权限位被剥离而可执行位被保留
        exe_info.external_attr = (stat.S_IFREG | stat.S_ISUID | 0o755) << 16
        zf.writestr(exe_info, b"#!/bin/sh\necho ok\n")
        # 小于 1 MiB 阈值的高压缩比配置文件不应触发误报
        zf.writestr("mytool-1.0/config.json", b" " * (200 * 1024))
        zf.writestr("mytool-1.0/empty.txt", b"")

    extracted = loader.extract_zip(str(zip_path), persistent=False)
    try:
        bin_path = Path(extracted) / "bin" / "mytool"
        assert bin_path.read_bytes() == b"#!/bin/sh\necho ok\n"
        assert (Path(extracted) / "config.json").read_bytes() == b" " * (200 * 1024)
        assert (Path(extracted) / "empty.txt").read_bytes() == b""
        if os.name != "nt":
            mode = stat.S_IMODE(bin_path.stat().st_mode)
            assert mode & stat.S_IXUSR
            assert not (mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX))
    finally:
        loader.cleanup()


