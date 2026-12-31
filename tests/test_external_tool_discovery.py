"""外部工具发现链集成测试（消费者侧）。

锁定「便携目录 → plugins/<tool>.zip 预置包 → manifest 下载兜底 → PATH」这条
发现路径（B0 起步骤 1-3 收拢在 base.ExternalTool._resolve_executable）。
此处对 PackageStore 替身化，专测「发现/装配」逻辑，零网络、零真二进制；
zip 解压与安全审查本身由 test_bundle_zip_safety.py 覆盖。
"""
import os
import json
import shutil
import time
import zipfile

import pytest

from core.external_tools.base import ExternalTool
from core.external_tools.ghostscript_tool import GhostscriptTool
from core.external_tools.libreoffice_tool import LibreOfficeTool
from core.external_tools.pandoc_tool import PandocTool


@pytest.fixture
def tool_env(tmp_path, monkeypatch):
    """app_root/resource 定向 tmp；重置工具缓存与 GS_LIB。

    patch 源模块而非工具别名：发现链已收拢进 base，资源函数在 base 内
    以晚导入方式从 core.utils.resource_path 取。
    """
    monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
    monkeypatch.setattr(
        "core.utils.resource_path.get_resource_path",
        lambda rel: str(tmp_path / "_no_internal" / rel),
    )
    monkeypatch.delenv("GS_LIB", raising=False)
    tool = GhostscriptTool()
    tool.clear_cache()
    yield tool, tmp_path
    tool.clear_cache()
    # _set_gs_lib 会直写 os.environ["GS_LIB"]（不走 monkeypatch），teardown 必须清掉，
    # 否则泄漏的 tmp 路径会让同一进程后续真实 GS 调用找不到资源而失败
    os.environ.pop("GS_LIB", None)


def _make_extracted_gs(root):
    """构造一个模拟已解压的便携 ghostscript 目录"""
    gs_dir = root / "libs" / "ghostscript"
    (gs_dir / "lib").mkdir(parents=True)
    (gs_dir / "gswin64c.exe").write_bytes(b"fake")
    (gs_dir / "lib" / "gs_init.ps").write_text("% init", encoding="utf-8")
    return gs_dir


def _make_preplaced_zip(path, entries):
    """构造预置包 plugins/<tool>.zip（条目=发现链第一个真实来源）"""
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def test_discovers_from_plugins_dir(tool_env, monkeypatch):
    tool, tmp_path = tool_env
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    _make_preplaced_zip(plugins / "ghostscript.zip", {
        "ghostscript/gswin64c.exe": b"binary",
        "ghostscript/lib/gs_init.ps": b"% init",
    })

    extracted = _make_extracted_gs(tmp_path)
    monkeypatch.setattr(
        "core.tools.package_store.PackageStore.install",
        lambda self, name, **kw: str(extracted),
    )

    assert tool.check_installed() is True
    assert os.path.basename(tool.get_path()) == "gswin64c.exe"
    assert tool.get_source() == "portable"
    assert os.environ.get("GS_LIB") == str(extracted / "lib")


def test_bundle_absent_reports_not_found(tool_env, monkeypatch):
    tool, tmp_path = tool_env
    # 无 zip/manifest/PATH/Program Files 安装
    monkeypatch.setattr(
        "core.external_tools.base.shutil.which", lambda name: None
    )
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "no_such_pf"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "no_such_pf86"))

    assert tool.check_installed() is False
    assert tool.get_path() is None
    assert tool.get_source() is None


def test_uses_cached_libs_dir_without_install(tool_env, monkeypatch):
    tool, tmp_path = tool_env
    # libs/ghostscript 已存在 → 不应触发安装
    _make_extracted_gs(tmp_path)

    def _fail(*a, **k):
        raise AssertionError("已解压的 libs 目录存在时不应再触发安装")

    monkeypatch.setattr(
        "core.tools.package_store.PackageStore.install", _fail
    )

    assert tool.check_installed() is True
    assert tool.get_source() == "portable"


def _write_manifest(tmp_path, tool_name, sha256):
    plugins = tmp_path / "_no_internal" / "plugins"
    plugins.mkdir(parents=True, exist_ok=True)
    (plugins / "manifest.json").write_text(
        json.dumps({tool_name: {"url": "https://example.invalid/x.zip", "sha256": sha256}}),
        encoding="utf-8",
    )


def test_stale_portable_dir_triggers_reinstall(tool_env, monkeypatch):
    tool, tmp_path = tool_env
    extracted = _make_extracted_gs(tmp_path)
    _write_manifest(tmp_path, "ghostscript", "ab" * 32)
    # 目录标记是旧版本，manifest 已是新 sha256 → 过期
    (extracted / ".source-id").write_text("sha256:" + "cd" * 32, encoding="utf-8")

    installs = []

    def _fake_install(self, name, **kw):
        installs.append(name)
        extracted.mkdir(parents=True, exist_ok=True)
        (extracted / "gswin64c.exe").write_bytes(b"fake")
        return str(extracted)

    monkeypatch.setattr("core.tools.package_store.PackageStore.install", _fake_install)

    assert tool.check_installed() is True
    assert installs == ["ghostscript"]


def test_current_portable_dir_skips_reinstall(tool_env, monkeypatch):
    tool, tmp_path = tool_env
    extracted = _make_extracted_gs(tmp_path)
    _write_manifest(tmp_path, "ghostscript", "ab" * 32)
    (extracted / ".source-id").write_text("sha256:" + "ab" * 32, encoding="utf-8")

    def _fail(*a, **k):
        raise AssertionError("未过期的持久目录不应触发重装")

    monkeypatch.setattr("core.tools.package_store.PackageStore.install", _fail)

    assert tool.check_installed() is True
    assert tool.get_source() == "portable"


def test_failed_update_preserves_and_uses_existing_tool(tool_env, monkeypatch):
    tool, tmp_path = tool_env
    installed = _make_extracted_gs(tmp_path)
    _write_manifest(tmp_path, "ghostscript", "ab" * 32)
    marker = installed / ".source-id"
    marker.write_text("sha256:" + "cd" * 32, encoding="utf-8")
    monkeypatch.setattr("core.tools.package_store.PackageStore.install", lambda *args, **kwargs: None)

    assert tool.check_installed() is True
    assert tool.get_path() == str(installed / "gswin64c.exe")
    assert (installed / "gswin64c.exe").read_bytes() == b"fake"
    assert marker.read_text(encoding="utf-8") == "sha256:" + "cd" * 32


class TestLibreOfficeDiscovery:
    """LibreOffice 发现链（便携目录 → 预置包/上游安装 → PATH → 系统路径）"""

    @pytest.fixture
    def lo_env(self, tmp_path, monkeypatch):
        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        monkeypatch.setattr(
            "core.utils.resource_path.get_resource_path",
            lambda rel: str(tmp_path / "_no_internal" / rel),
        )
        monkeypatch.setattr(
            "core.external_tools.base.shutil.which", lambda name: None
        )
        monkeypatch.setenv("ProgramFiles", str(tmp_path / "no_such_pf"))
        monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "no_such_pf86"))
        tool = LibreOfficeTool()
        tool.clear_cache()
        yield tool, tmp_path
        tool.clear_cache()

    def test_discovers_from_plugins_dir(self, lo_env, monkeypatch):
        tool, tmp_path = lo_env
        plugins = tmp_path / "plugins"
        plugins.mkdir()
        _make_preplaced_zip(plugins / "libreoffice.zip", {
            "libreoffice/program/soffice.exe": b"binary",
        })

        extracted = tmp_path / "libs" / "libreoffice"
        (extracted / "program").mkdir(parents=True)
        (extracted / "program" / "soffice.exe").write_bytes(b"fake")

        monkeypatch.setattr(
            "core.tools.package_store.PackageStore.install",
            lambda self, name, **kw: str(extracted),
        )

        assert tool.check_installed() is True
        assert os.path.basename(tool.get_path()) == "soffice.exe"
        assert tool.get_source() == "portable"

    def test_uses_existing_libs_dir_without_install(self, lo_env, monkeypatch):
        tool, tmp_path = lo_env
        extracted = tmp_path / "libs" / "libreoffice"
        (extracted / "program").mkdir(parents=True)
        (extracted / "program" / "soffice.exe").write_bytes(b"fake")

        def _fail(*a, **k):
            raise AssertionError("libs 目录已存在时不应再触发安装")

        monkeypatch.setattr(
            "core.tools.package_store.PackageStore.install", _fail
        )

        assert tool.check_installed() is True
        assert tool.get_source() == "portable"

    def test_absent_reports_not_found(self, lo_env):
        tool, _ = lo_env
        assert tool.check_installed() is False
        assert tool.get_source() is None

    def test_portable_branch_uses_version_cache(self, lo_env, monkeypatch):
        """回归：便携分支也必须走 probe_version（曾绕过缓存）。

        该分支的参数名是 portable_exe 而非 path，靠人工逐一比对 _find()
        的调用点时极易漏掉；此用例直接锁死行为。
        """
        tool, tmp_path = lo_env
        extracted = tmp_path / "libs" / "libreoffice"
        (extracted / "program").mkdir(parents=True)
        (extracted / "program" / "soffice.exe").write_bytes(b"fake")

        seen = []
        monkeypatch.setattr(tool, "probe_version",
                            lambda p: seen.append(p) or "24.2.0")
        monkeypatch.setattr(tool, "_get_version_from_exe",
                            lambda p: (_ for _ in ()).throw(
                                AssertionError("便携分支不得绕过 probe_version")))

        assert tool.get_version() == "24.2.0"
        assert seen and os.path.basename(seen[0]) == "soffice.exe"


class TestRefreshStatusAsync:
    """refresh_status_async 的线程生命周期回归。

    历史 bug：每次调用新建 QThread，界面重复触发（构造 + showEvent）时前一个
    仍在运行的线程被替换、引用归零 → 运行中的 QThread 被析构 → 进程硬崩
    （Qt Fatal: Destroyed while thread is still running）。故 resolver 必须常驻复用。
    """

    def _pump(self, deadline_ms=4000):
        """驱动主线程事件循环，直到 deadline（QThread 的回调经队列信号投递）。"""
        from PyQt6.QtCore import QElapsedTimer
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        timer = QElapsedTimer()
        timer.start()
        while timer.elapsed() < deadline_ms:
            app.processEvents()
            time.sleep(0.01)

    def test_reuses_single_resolver(self, qapp, tool_env):
        tool, _ = tool_env
        first = tool.refresh_status_async(lambda s: None)
        second = tool.refresh_status_async(lambda s: None)
        assert first is second

    def test_repeated_calls_all_callbacks_fire(self, qapp, tool_env):
        """飞行中/已完成的重复调用都不能丢回调，且不得重建线程"""
        tool, _ = tool_env
        got = []
        tool.refresh_status_async(got.append)
        tool.refresh_status_async(got.append)   # 飞行中追加
        resolver = tool._resolver
        self._pump(3000)
        tool.refresh_status_async(got.append)   # 已结束后再调用
        self._pump(3000)
        assert tool._resolver is resolver
        assert len(got) == 3
        assert all(isinstance(s, dict) and "installed" in s for s in got)

    def test_callback_runs_on_main_thread(self, qapp, tool_env):
        import threading
        tool, _ = tool_env
        box = {}
        def cb(status):
            box["thread"] = threading.current_thread()
        tool.refresh_status_async(cb)
        self._pump(3000)
        assert box["thread"] is threading.main_thread()


class _FakeConfig:
    """内存版配置替身，隔离用户配置文件。"""

    def __init__(self):
        self._data = {}
        self.saved = 0

    def get(self, key_path, default=None):
        node = self._data
        for k in key_path.split('.'):
            if not isinstance(node, dict) or k not in node:
                return default
            node = node[k]
        return node

    def set(self, key_path, value):
        keys = key_path.split('.')
        node = self._data
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        node[keys[-1]] = value

    def save(self):
        self.saved += 1


class _ProbeTool(ExternalTool):
    """探针计数用的最小 ExternalTool 子类。"""

    name = "probe_tool"

    def __init__(self):
        self.probe_calls = 0

    def check_installed(self):
        return True

    def get_version(self):
        return "1.0"

    def get_path(self):
        return "/nonexistent/exe"

    def _get_version_from_exe(self, path):
        self.probe_calls += 1
        return f"v{self.probe_calls}"


class TestVersionProbeCache:
    """probe_version 的持久缓存：命中跳过子进程，文件变更即失效。"""

    def _make(self, monkeypatch, tmp_path):
        exe = tmp_path / "tool.exe"
        exe.write_bytes(b"binary-content")
        tool = _ProbeTool()
        fake = _FakeConfig()
        monkeypatch.setattr(ExternalTool, "_version_cache_config", staticmethod(lambda: fake))
        return tool, exe, fake

    def test_second_call_hits_cache(self, monkeypatch, tmp_path):
        tool, exe, fake = self._make(monkeypatch, tmp_path)
        assert tool.probe_version(str(exe)) == "v1"
        assert tool.probe_version(str(exe)) == "v1"
        assert tool.probe_calls == 1

    def test_new_instance_reuses_cache(self, monkeypatch, tmp_path):
        """跨实例（模拟重启）命中同一份缓存，不再 spawn 子进程。"""
        tool, exe, fake = self._make(monkeypatch, tmp_path)
        tool.probe_version(str(exe))
        fresh = _ProbeTool()
        assert fresh.probe_version(str(exe)) == "v1"
        assert fresh.probe_calls == 0

    def test_same_content_at_new_path_hits(self, monkeypatch, tmp_path):
        """回归：缓存不得把路径计入命中条件。

        temporary 模式每次启动都解压到新的 session_xxxx 目录——路径每变一次，
        内容却完全相同。按路径匹配会让跨启动缓存永不命中（实测每次启动都重新
        探测），故命中条件只认 (mtime, size) 指纹。
        """
        tool, exe, fake = self._make(monkeypatch, tmp_path)
        other_dir = tmp_path / "session_other" / "pandoc"
        other_dir.mkdir(parents=True)
        other_exe = other_dir / "pandoc.exe"
        shutil.copy2(exe, other_exe)

        assert tool.probe_version(str(exe)) == "v1"
        assert tool.probe_version(str(other_exe)) == "v1"
        assert tool.probe_calls == 1

    def test_mtime_change_invalidates(self, monkeypatch, tmp_path):
        tool, exe, fake = self._make(monkeypatch, tmp_path)
        tool.probe_version(str(exe))
        os.utime(exe, (0, 0))
        assert tool.probe_version(str(exe)) == "v2"
        assert tool.probe_calls == 2

    def test_size_change_invalidates(self, monkeypatch, tmp_path):
        tool, exe, fake = self._make(monkeypatch, tmp_path)
        tool.probe_version(str(exe))
        exe.write_bytes(b"binary-content-changed")
        assert tool.probe_version(str(exe)) == "v2"

    def test_probe_failure_not_cached(self, monkeypatch, tmp_path):
        tool, exe, fake = self._make(monkeypatch, tmp_path)

        def _boom(path):
            raise OSError("spawn failed")

        monkeypatch.setattr(tool, "_get_version_from_exe", _boom)
        assert tool.probe_version(str(exe)) is None
        assert fake.saved == 0


@pytest.fixture
def pandoc_env(tmp_path, monkeypatch):
    """pandoc 专用环境：资源定向 tmp、shutil.which 置空。"""
    monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
    monkeypatch.setattr(
        "core.utils.resource_path.get_resource_path",
        lambda rel: str(tmp_path / "_no_internal" / rel),
    )
    monkeypatch.setattr(
        "core.external_tools.base.shutil.which", lambda name: None
    )
    tool = PandocTool()
    tool.clear_cache()
    yield tool, tmp_path
    tool.clear_cache()


def test_discovers_from_preplaced_zip(pandoc_env):
    """plugins/<tool>.zip（预置官方包）走真 extract_zip，命中 portable。"""
    import hashlib

    tool, tmp_path = pandoc_env
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    zip_path = plugins / "pandoc.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("pandoc/pandoc.exe", b"official-binary")
    _write_manifest(tmp_path, "pandoc", hashlib.sha256(zip_path.read_bytes()).hexdigest())

    assert tool.check_installed() is True
    assert tool.get_source() == "portable"
    assert "pandoc.exe" in tool.get_path()


def test_manifest_absent_and_no_zip_falls_back(pandoc_env):
    """无 zip、无 manifest、无 PATH → 未安装（不触发任何下载）。"""
    tool, _ = pandoc_env
    assert tool.check_installed() is False
    assert tool.get_source() is None


class _StubTool(ExternalTool):
    name = "stubtool"
    display_name = "Stub"
    download_url = ""

    def _find(self):
        return {"found": False, "path": None, "version": None, "source": None}

    def check_installed(self):
        return False

    def get_path(self):
        return None

    def get_version(self):
        return None


class TestToolInstallWorker:
    """安装 worker：跨线程把 install 结果转成 (installed, version)。

    锁两个真实坑：run() 内引用 AppLogger 曾漏 import（NameError 让整个
    异步安装在生产路径必炸）；install 抛异常时必须降级为 finished(False)
    而不是崩线程。
    """

    @pytest.mark.parametrize("persistent", [False, True])
    def test_success_reports_version(self, qtbot, monkeypatch, pandoc_env, persistent):
        from core.external_tools.base import _ToolInstallWorker
        from core.tools.package_store import PackageStore

        import hashlib

        tool, root = pandoc_env
        (root / "plugins").mkdir()
        zip_path = _make_preplaced_zip(
            root / "plugins" / "pandoc.zip", {"pandoc/pandoc.exe": b"installed executable"}
        )
        _write_manifest(root, "pandoc", hashlib.sha256(zip_path.read_bytes()).hexdigest())
        config = _FakeConfig()
        config.set("app.plugin_mode", "persistent" if persistent else "temporary")
        monkeypatch.setattr("config.loader.ConfigLoader", lambda: config)
        monkeypatch.setattr(tool, "_get_version_from_exe", lambda path: "1.2.3")
        install = PackageStore.install
        modes = []

        def counted_install(self, name, **kwargs):
            modes.append(kwargs.get("persistent"))
            return install(self, name, **kwargs)

        monkeypatch.setattr(PackageStore, "install", counted_install)

        worker = _ToolInstallWorker(tool)
        got = []
        worker.signals.finished.connect(lambda ok, ver: got.append((ok, ver)))
        worker.run()
        assert got == [(True, "1.2.3")]
        assert modes == [persistent]
        from pathlib import Path
        assert Path(tool.get_path()).read_bytes() == b"installed executable"

    def test_repeated_install_worker_rejected_while_running(self, qtbot, monkeypatch, pandoc_env):
        from threading import Event
        from core.external_tools.base import _ToolInstallWorker

        tool, _ = pandoc_env
        started, release = Event(), Event()

        def blocked_install(*args, **kwargs):
            started.set()
            release.wait(timeout=5)
            return None

        monkeypatch.setattr("core.tools.package_store.PackageStore.install", blocked_install)
        worker = _ToolInstallWorker(tool)
        worker.start()
        try:
            assert started.wait(timeout=2)
            with pytest.raises(RuntimeError):
                _ToolInstallWorker(tool)
        finally:
            release.set()
            assert worker.wait(3000)

    def test_install_failure_degrades(self, qtbot, monkeypatch):
        from core.external_tools.base import _ToolInstallWorker

        tool = _StubTool()

        def _boom(self, name, **kw):
            raise OSError("network down")

        monkeypatch.setattr("core.tools.package_store.PackageStore.install", _boom)

        worker = _ToolInstallWorker(tool)
        got = []
        worker.signals.finished.connect(lambda ok, ver: got.append((ok, ver)))
        worker.run()
        assert got == [(False, None)]

    def test_cancel_flag_stops_download(self, qtbot, monkeypatch):
        from core.external_tools.base import _ToolInstallWorker

        tool = _StubTool()
        seen = {}

        def _install(self, name, on_progress=None, should_cancel=None, **kw):
            seen["cancel_fn"] = should_cancel
            return None

        monkeypatch.setattr("core.tools.package_store.PackageStore.install", _install)
        worker = _ToolInstallWorker(tool)
        worker.cancel()
        worker.run()
        assert seen["cancel_fn"]() is True


def test_resolver_restarts_for_request_added_after_result(qtbot, tool_env, monkeypatch):
    from threading import Event
    from core.external_tools.base import _StatusResolver

    release = Event()
    original_run = _StatusResolver.run

    def delayed_exit(self):
        original_run(self)
        release.wait(timeout=3)

    monkeypatch.setattr(_StatusResolver, "run", delayed_exit)
    tool, _ = tool_env
    results = []

    def first_result(status):
        tool.refresh_status_async(results.append)
        release.set()

    try:
        tool.refresh_status_async(first_result)
        qtbot.waitUntil(lambda: bool(results), timeout=3000)
        assert results[0]["name"] == "ghostscript"
    finally:
        release.set()
        assert tool._resolver.wait(3000)


class TestConcurrentExternalTools:
    """工具级锁与非阻塞 I/O 并发回归测试。"""

    def test_per_tool_locks_replace_global_resolve_lock(self):
        import core.external_tools.base as base_mod

        assert not hasattr(base_mod, "_RESOLVE_LOCK")
        gs = GhostscriptTool()
        pandoc = PandocTool()
        lo = LibreOfficeTool()
        locks = {id(gs._get_lock()), id(pandoc._get_lock()), id(lo._get_lock())}
        assert len(locks) == 3

    def test_unrelated_tools_probe_version_concurrently(self, qtbot, tmp_path, monkeypatch):
        """两个独立工具的 refresh_status_async 必须并发执行 probe_version，不得串行阻塞。"""
        from threading import Barrier

        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        monkeypatch.setattr(
            "core.utils.resource_path.get_resource_path",
            lambda rel: str(tmp_path / "_no_internal" / rel),
        )
        monkeypatch.setattr("core.external_tools.base.shutil.which", lambda name: None)
        monkeypatch.delenv("GS_LIB", raising=False)

        _make_extracted_gs(tmp_path)
        pandoc_dir = tmp_path / "libs" / "pandoc"
        pandoc_dir.mkdir(parents=True)
        (pandoc_dir / "pandoc.exe").write_bytes(b"fake-pandoc")

        gs = GhostscriptTool()
        pandoc = PandocTool()
        gs.clear_cache()
        pandoc.clear_cache()

        barrier = Barrier(2)
        probe_delay = 0.2

        def slow_probe(version):
            def _probe(_path):
                # 若两个工具被全局锁串行化，Barrier(2) 会直接超时失败
                barrier.wait(timeout=3)
                time.sleep(probe_delay)
                return version
            return _probe

        monkeypatch.setattr(gs, "probe_version", slow_probe("10.03.1"))
        monkeypatch.setattr(pandoc, "probe_version", slow_probe("3.12.1"))

        results = {}
        start = time.monotonic()
        try:
            gs.refresh_status_async(lambda status: results.__setitem__("ghostscript", status))
            pandoc.refresh_status_async(lambda status: results.__setitem__("pandoc", status))
            qtbot.waitUntil(lambda: len(results) == 2, timeout=4000)
            elapsed = time.monotonic() - start

            assert results["ghostscript"]["installed"] is True
            assert results["ghostscript"]["version"] == "10.03.1"
            assert results["pandoc"]["installed"] is True
            assert results["pandoc"]["version"] == "3.12.1"
            # 两个 0.2s 探测并行完成应明显小于串行耗时（0.4s+）
            assert elapsed < probe_delay * 1.9 + 1.0
        finally:
            if getattr(gs, "_resolver", None):
                assert gs._resolver.wait(3000)
            if getattr(pandoc, "_resolver", None):
                assert pandoc._resolver.wait(3000)
            gs.clear_cache()
            pandoc.clear_cache()
            os.environ.pop("GS_LIB", None)

    def test_slow_install_download_does_not_block_other_tool_status_refresh(
        self, qtbot, tmp_path, monkeypatch
    ):
        """一个工具正在慢速下载安装包时，另一个工具的状态刷新必须立即完成。"""
        import hashlib
        import io
        from threading import Event
        from core.external_tools.base import _ToolInstallWorker
        from core.tools.downloader import Downloader

        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        monkeypatch.setattr(
            "core.utils.resource_path.get_resource_path",
            lambda rel: str(tmp_path / "_no_internal" / rel),
        )
        monkeypatch.setattr("core.external_tools.base.shutil.which", lambda name: None)
        monkeypatch.delenv("GS_LIB", raising=False)

        # Ghostscript 已就绪
        _make_extracted_gs(tmp_path)

        # Pandoc 走 manifest 下载链路
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("pandoc-3.12.1/pandoc.exe", b"downloaded-pandoc")
        payload = buf.getvalue()
        _write_manifest(tmp_path, "pandoc", hashlib.sha256(payload).hexdigest())

        config = _FakeConfig()
        config.set("app.plugin_mode", "persistent")
        monkeypatch.setattr("config.loader.ConfigLoader", lambda: config)

        download_started = Event()
        release_download = Event()

        def blocking_download(self, url, dest_path, expected_sha256=None,
                              on_progress=None, should_cancel=None, **kwargs):
            download_started.set()
            assert release_download.wait(timeout=5), "下载等待释放超时"
            with open(dest_path, "wb") as fh:
                fh.write(payload)
            if on_progress is not None:
                on_progress(len(payload), len(payload))
            return dest_path

        monkeypatch.setattr(Downloader, "download", blocking_download)

        pandoc = PandocTool()
        gs = GhostscriptTool()
        pandoc.clear_cache()
        gs.clear_cache()
        monkeypatch.setattr(pandoc, "probe_version", lambda _p: "3.12.1")
        monkeypatch.setattr(gs, "probe_version", lambda _p: "10.03.1")

        install_done = []
        gs_status = []
        worker = _ToolInstallWorker(pandoc)
        worker.signals.finished.connect(lambda ok, ver: install_done.append((ok, ver)))

        try:
            worker.start()
            assert download_started.wait(timeout=3)

            # Pandoc 仍阻塞在下载中，此时刷新 Ghostscript 状态必须立即完成
            gs.refresh_status_async(gs_status.append)
            qtbot.waitUntil(lambda: bool(gs_status), timeout=2000)

            assert not release_download.is_set()
            assert gs_status[0]["installed"] is True
            assert gs_status[0]["version"] == "10.03.1"

            # 释放 Pandoc 下载，确认安装正常完成
            release_download.set()
            qtbot.waitUntil(lambda: bool(install_done), timeout=3000)
            assert install_done == [(True, "3.12.1")]
        finally:
            release_download.set()
            assert worker.wait(3000)
            if getattr(gs, "_resolver", None):
                assert gs._resolver.wait(3000)
            pandoc.clear_cache()
            gs.clear_cache()
            os.environ.pop("GS_LIB", None)


class TestSharedDiscoveryHooks:
    """ExternalTool 基类共享 _find() 模板与子类钩子回归测试。"""

    def test_subclasses_inherit_shared_discovery_and_uninstall(self):
        """三个工具子类不再重复定义 _cache、访问器、_find() 或 portable uninstall()。"""
        shared_attrs = (
            "_cache",
            "_find",
            "check_installed",
            "get_version",
            "get_path",
            "get_source",
            "uninstall",
        )
        for cls in (GhostscriptTool, LibreOfficeTool, PandocTool):
            for attr in shared_attrs:
                assert attr not in cls.__dict__, f"{cls.__name__} 不应重复定义 {attr}"

    def test_shared_find_portable_hit_triggers_callback_and_caches(self, tmp_path, monkeypatch):
        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        monkeypatch.setattr(
            "core.utils.resource_path.get_resource_path",
            lambda rel: str(tmp_path / "_no_internal" / rel),
        )
        monkeypatch.setattr("core.external_tools.base.shutil.which", lambda name: None)

        tool_dir = tmp_path / "libs" / "sampletool"
        tool_dir.mkdir(parents=True)
        exe = tool_dir / "sample.exe"
        exe.write_bytes(b"fake")

        callbacks = []
        probes = []

        class _SampleTool(ExternalTool):
            name = "sampletool"
            executable_names = ("sample.exe",)

            def _on_portable_found(self, exe_path: str) -> None:
                callbacks.append(exe_path)

            def probe_version(self, exe_path: str):
                probes.append(exe_path)
                return "1.2.3"

        tool = _SampleTool()
        assert tool.check_installed() is True
        assert tool.get_path() == str(exe)
        assert tool.get_source() == "portable"
        assert tool.get_version() == "1.2.3"
        # 首次发现后命中缓存，不重复回调或探测
        assert callbacks == [str(exe)]
        assert probes == [str(exe)]

    def test_shared_find_uses_which_names_hook(self, tmp_path, monkeypatch):
        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        monkeypatch.setattr(
            "core.utils.resource_path.get_resource_path",
            lambda rel: str(tmp_path / "_no_internal" / rel),
        )
        seen_names = []

        def _fake_which(name):
            seen_names.append(name)
            return "/usr/local/bin/sample-cli" if name == "sample-cli" else None

        monkeypatch.setattr("core.external_tools.base.shutil.which", _fake_which)

        class _WhichTool(ExternalTool):
            name = "whichtool"
            executable_names = ("sample.exe",)
            which_names = ("sample-cli",)

            def probe_version(self, exe_path: str):
                return "2.0.0"

        tool = _WhichTool()
        assert tool.check_installed() is True
        assert tool.get_path() == "/usr/local/bin/sample-cli"
        assert tool.get_source() == "env"
        assert tool.get_version() == "2.0.0"
        assert seen_names == ["sample-cli"]

    def test_shared_find_system_fallback_with_preparsed_version_skips_probe(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        monkeypatch.setattr(
            "core.utils.resource_path.get_resource_path",
            lambda rel: str(tmp_path / "_no_internal" / rel),
        )
        monkeypatch.setattr("core.external_tools.base.shutil.which", lambda name: None)

        class _PreparsedFallbackTool(ExternalTool):
            name = "preparsed"
            executable_names = ("preparsed.exe",)

            def _find_system_fallback(self):
                return ("/opt/preparsed/bin/preparsed", "9.8.7")

            def probe_version(self, exe_path: str):
                raise AssertionError("已有预解析版本时不得调用 probe_version")

        tool = _PreparsedFallbackTool()
        assert tool.check_installed() is True
        assert tool.get_path() == "/opt/preparsed/bin/preparsed"
        assert tool.get_source() == "system"
        assert tool.get_version() == "9.8.7"

    def test_shared_find_system_fallback_without_preparsed_version_probes(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        monkeypatch.setattr(
            "core.utils.resource_path.get_resource_path",
            lambda rel: str(tmp_path / "_no_internal" / rel),
        )
        monkeypatch.setattr("core.external_tools.base.shutil.which", lambda name: None)

        probed = []

        class _ProbedFallbackTool(ExternalTool):
            name = "probed_fallback"
            executable_names = ("probed.exe",)

            def _find_system_fallback(self):
                return ("/opt/probed/bin/probed", None)

            def probe_version(self, exe_path: str):
                probed.append(exe_path)
                return "4.5.6"

        tool = _ProbedFallbackTool()
        assert tool.check_installed() is True
        assert tool.get_path() == "/opt/probed/bin/probed"
        assert tool.get_source() == "system"
        assert tool.get_version() == "4.5.6"
        assert probed == ["/opt/probed/bin/probed"]

    def test_ghostscript_windows_scan_skips_probe_version(self, tool_env, monkeypatch):
        tool, tmp_path = tool_env
        monkeypatch.setattr("core.external_tools.base.shutil.which", lambda name: None)
        monkeypatch.setattr("core.external_tools.ghostscript_tool.platform.system", lambda: "Windows")

        pf = tmp_path / "ProgramFiles"
        gs_bin = pf / "gs" / "gs10.06.0" / "bin"
        gs_bin.mkdir(parents=True)
        gs_exe = gs_bin / "gswin64c.exe"
        gs_exe.write_bytes(b"fake-gs")
        monkeypatch.setenv("ProgramFiles", str(pf))
        monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "no_pf86"))
        monkeypatch.setattr(
            tool,
            "probe_version",
            lambda _p: (_ for _ in ()).throw(AssertionError("Windows 扫描命中后不应调用 probe_version")),
        )

        assert tool.check_installed() is True
        assert tool.get_path() == str(gs_exe)
        assert tool.get_source() == "system"
        assert tool.get_version() == "10.06.0"

    def test_libreoffice_system_fallback_calls_probe_version(self, tmp_path, monkeypatch):
        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        monkeypatch.setattr(
            "core.utils.resource_path.get_resource_path",
            lambda rel: str(tmp_path / "_no_internal" / rel),
        )
        monkeypatch.setattr("core.external_tools.base.shutil.which", lambda name: None)

        tool = LibreOfficeTool()
        tool.clear_cache()
        fake_sys_path = str(tmp_path / "sys_lo" / "soffice")
        probed = []
        monkeypatch.setattr(tool, "_search_system_paths", lambda: fake_sys_path)
        monkeypatch.setattr(tool, "probe_version", lambda p: probed.append(p) or "24.8.1")

        assert tool.check_installed() is True
        assert tool.get_path() == fake_sys_path
        assert tool.get_source() == "system"
        assert tool.get_version() == "24.8.1"
        assert probed == [fake_sys_path]


class TestPortableUninstall:
    """共享便携版 uninstall() 与 libs/ 目录边界校验测试。"""

    @pytest.mark.parametrize(
        ("tool_cls", "exe_name"),
        [
            (GhostscriptTool, "gswin64c.exe"),
            (PandocTool, "pandoc.exe"),
        ],
    )
    def test_uninstall_deletes_portable_dir_inside_libs(
        self, tmp_path, monkeypatch, tool_cls, exe_name
    ):
        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        monkeypatch.setattr(
            "core.utils.resource_path.get_resource_path",
            lambda rel: str(tmp_path / "_no_internal" / rel),
        )
        monkeypatch.setattr("core.external_tools.base.shutil.which", lambda name: None)
        monkeypatch.setenv("ProgramFiles", str(tmp_path / "no_pf"))
        monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "no_pf86"))
        monkeypatch.delenv("GS_LIB", raising=False)

        tool = tool_cls()
        tool.clear_cache()
        install_dir = tmp_path / "libs" / tool.name
        install_dir.mkdir(parents=True)
        (install_dir / exe_name).write_bytes(b"fake-bin")
        monkeypatch.setattr(tool, "probe_version", lambda _p: "1.0.0")

        try:
            assert tool.check_installed() is True
            assert tool.get_source() == "portable"
            assert tool.uninstall() is True
            assert not install_dir.exists()
            assert tool.check_installed() is False
        finally:
            tool.clear_cache()
            os.environ.pop("GS_LIB", None)

    def test_uninstall_refuses_non_portable_source(self, tmp_path, monkeypatch):
        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        monkeypatch.setattr(
            "core.utils.resource_path.get_resource_path",
            lambda rel: str(tmp_path / "_no_internal" / rel),
        )
        env_dir = tmp_path / "env_bin"
        env_dir.mkdir()
        env_exe = env_dir / "pandoc"
        env_exe.write_bytes(b"env-bin")
        monkeypatch.setattr("core.external_tools.base.shutil.which", lambda name: str(env_exe))

        tool = PandocTool()
        tool.clear_cache()
        monkeypatch.setattr(tool, "probe_version", lambda _p: "3.1.0")

        assert tool.get_source() == "env"
        assert tool.uninstall() is False
        assert env_dir.exists()

    @pytest.mark.parametrize("outside_rel", ["external/pandoc", "libs_outside/pandoc", "libs"])
    def test_uninstall_refuses_directory_outside_or_equal_to_libs(
        self, tmp_path, monkeypatch, outside_rel
    ):
        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        (tmp_path / "libs").mkdir(exist_ok=True)
        outside_dir = tmp_path / outside_rel
        outside_dir.mkdir(parents=True, exist_ok=True)
        outside_exe = outside_dir / "pandoc.exe"
        outside_exe.write_bytes(b"fake")

        tool = PandocTool()
        tool.clear_cache()
        monkeypatch.setattr(
            tool,
            "_find",
            lambda: {
                "found": True,
                "path": str(outside_exe),
                "version": "3.1.0",
                "source": "portable",
            },
        )

        assert tool.uninstall() is False
        assert outside_dir.exists()
        assert outside_exe.exists()

    def test_uninstall_returns_false_when_opted_out(self, tmp_path, monkeypatch):
        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        monkeypatch.setattr(
            "core.utils.resource_path.get_resource_path",
            lambda rel: str(tmp_path / "_no_internal" / rel),
        )
        monkeypatch.setattr("core.external_tools.base.shutil.which", lambda name: None)

        lo_dir = tmp_path / "libs" / "libreoffice" / "program"
        lo_dir.mkdir(parents=True)
        exe_name = LibreOfficeTool.executable_names[0]
        (lo_dir / exe_name).write_bytes(b"fake-lo")

        tool = LibreOfficeTool()
        tool.clear_cache()
        monkeypatch.setattr(tool, "probe_version", lambda _p: "24.2.0")

        assert tool.check_installed() is True
        assert tool.get_source() == "portable"
        assert tool.uninstall() is False
        assert lo_dir.exists()

    @pytest.mark.parametrize(
        ("tool_cls", "exe_name"),
        [
            (GhostscriptTool, "gswin64c.exe"),
            (PandocTool, "pandoc.exe"),
        ],
    )
    def test_uninstall_skips_recheck_probe_and_reinstall_even_when_stale(
        self, tmp_path, monkeypatch, tool_cls, exe_name
    ):
        """卸载便携目录时不得触发 check_installed / probe_version / _install_from_package（即使 .source-id 过期）。"""
        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        monkeypatch.setattr(
            "core.utils.resource_path.get_resource_path",
            lambda rel: str(tmp_path / "_no_internal" / rel),
        )
        monkeypatch.setattr("core.external_tools.base.shutil.which", lambda name: None)

        tool = tool_cls()
        tool.clear_cache()
        install_dir = tmp_path / "libs" / tool.name
        install_dir.mkdir(parents=True)
        (install_dir / exe_name).write_bytes(b"fake-bin")
        # 构造过期 .source-id 与 manifest 冲突
        _write_manifest(tmp_path, tool.name, "ab" * 32)
        (install_dir / ".source-id").write_text("sha256:" + "cd" * 32, encoding="utf-8")

        # 预置缓存与包目录状态，验证卸载成功后一并清空
        tool._cache = {"found": True, "path": str(install_dir / exe_name), "version": "1.0.0", "source": "portable"}
        tool._package_dir = str(install_dir)
        tool._package_identity = "sha256:" + "cd" * 32

        def _forbid(name):
            def _fail(*args, **kwargs):
                raise AssertionError(f"uninstall() 不得调用 {name}")
            return _fail

        monkeypatch.setattr(tool, "check_installed", _forbid("check_installed"))
        monkeypatch.setattr(tool, "probe_version", _forbid("probe_version"))
        monkeypatch.setattr(tool, "_install_from_package", _forbid("_install_from_package"))
        monkeypatch.setattr("core.tools.package_store.PackageStore.install", _forbid("PackageStore.install"))

        assert tool.uninstall() is True
        assert not install_dir.exists()
        assert tool._cache is None
        assert tool._package_dir is None
        assert tool._package_identity is None

    @pytest.mark.parametrize("outside_rel", ["external/pandoc", "libs_outside/pandoc", "libs"])
    def test_uninstall_commonpath_guard_blocks_outside_exe_path(
        self, tmp_path, monkeypatch, outside_rel
    ):
        """即使 _exe_in_dirs 返回 libs/ 外部或 libs/ 根目录路径，commonpath 校验仍须拒绝删除。"""
        monkeypatch.setattr("core.utils.resource_path.get_app_root", lambda: str(tmp_path))
        (tmp_path / "libs").mkdir(exist_ok=True)
        outside_dir = tmp_path / outside_rel
        outside_dir.mkdir(parents=True, exist_ok=True)
        outside_exe = outside_dir / "pandoc.exe"
        outside_exe.write_bytes(b"fake")

        tool = PandocTool()
        tool.clear_cache()
        monkeypatch.setattr(tool, "_exe_in_dirs", lambda *args, **kwargs: str(outside_exe))

        assert tool.uninstall() is False
        assert outside_dir.exists()
        assert outside_exe.exists()


class TestToolUninstallWorker:
    """后台卸载工作线程与安装/卸载互斥回归测试。"""

    @pytest.mark.parametrize("uninstall_result", [True, False])
    def test_uninstall_worker_emits_bool_result(self, qtbot, uninstall_result):
        from types import SimpleNamespace
        from core.external_tools.base import _ToolUninstallWorker

        tool = _StubTool()
        called = []
        manager = SimpleNamespace(
            uninstall_tool=lambda name: called.append(name) or uninstall_result
        )

        worker = _ToolUninstallWorker(manager, tool)
        got = []
        worker.signals.finished.connect(got.append)
        worker.run()

        assert called == [tool.name]
        assert got == [uninstall_result]

    def test_uninstall_worker_exception_degrades_to_false(self, qtbot):
        from types import SimpleNamespace
        from core.external_tools.base import _ToolUninstallWorker

        tool = _StubTool()

        def _boom(_name):
            raise PermissionError("file locked")

        manager = SimpleNamespace(uninstall_tool=_boom)
        worker = _ToolUninstallWorker(manager, tool)
        got = []
        worker.signals.finished.connect(got.append)
        worker.run()

        assert got == [False]

    def test_concurrent_uninstall_and_install_workers_rejected(self, qtbot, monkeypatch, pandoc_env):
        from threading import Event
        from types import SimpleNamespace
        from core.external_tools.base import _ToolInstallWorker, _ToolUninstallWorker

        tool, _ = pandoc_env

        # 1. 卸载进行中：拒绝并发卸载与并发安装
        u_started, u_release = Event(), Event()

        def blocked_uninstall(_name):
            u_started.set()
            u_release.wait(timeout=5)
            return True

        manager = SimpleNamespace(uninstall_tool=blocked_uninstall)
        u_worker = _ToolUninstallWorker(manager, tool)
        u_worker.start()
        try:
            assert u_started.wait(timeout=2)
            with pytest.raises(RuntimeError):
                _ToolUninstallWorker(manager, tool)
            with pytest.raises(RuntimeError):
                _ToolInstallWorker(tool)
        finally:
            u_release.set()
            assert u_worker.wait(3000)

        # 等待主线程信号释放 _uninstall_worker 引用
        qtbot.waitUntil(lambda: getattr(tool, "_uninstall_worker", None) is None, timeout=3000)

        # 2. 安装进行中：拒绝并发卸载
        i_started, i_release = Event(), Event()

        def blocked_install(*args, **kwargs):
            i_started.set()
            i_release.wait(timeout=5)
            return None

        monkeypatch.setattr("core.tools.package_store.PackageStore.install", blocked_install)
        i_worker = _ToolInstallWorker(tool)
        i_worker.start()
        try:
            assert i_started.wait(timeout=2)
            with pytest.raises(RuntimeError):
                _ToolUninstallWorker(manager, tool)
        finally:
            i_release.set()
            assert i_worker.wait(3000)



