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

