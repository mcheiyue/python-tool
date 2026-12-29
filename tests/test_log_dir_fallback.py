import pathlib

from core.utils import resource_path


def _deny_writes_under(monkeypatch, blocked: pathlib.Path):
    real_mkdir = pathlib.Path.mkdir

    def deny(self, *args, **kwargs):
        if str(self).startswith(str(blocked)):
            raise PermissionError(13, "denied", str(self))
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "mkdir", deny)


def test_data_root_falls_back_when_app_dir_unwritable(monkeypatch, tmp_path):
    """装到 Program Files 时程序目录只读，可写状态必须落到用户数据目录而不是崩掉。"""
    fake_app = tmp_path / "ProgramFilesApp"
    fake_app.mkdir()
    local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setattr(resource_path, "get_app_root", lambda: str(fake_app))
    monkeypatch.setenv("LOCALAPPDATA", str(local_appdata))
    _deny_writes_under(monkeypatch, fake_app)

    data_root = resource_path.get_data_root()
    log_dir = resource_path.get_log_dir()

    assert data_root == local_appdata / "OfficeToolkit"
    assert log_dir == data_root / "logs"
    assert log_dir.is_dir()


def test_data_root_falls_back_when_dir_exists_but_unwritable(monkeypatch, tmp_path):
    """目录已存在但不可写时必须回退：mkdir(exist_ok=True) 对已存在目录是空操作，
    只靠 mkdir 判断会把只读目录误判为可写，随后写日志才崩。"""
    fake_app = tmp_path / "ExistingApp"
    (fake_app / "logs").mkdir(parents=True)
    local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setattr(resource_path, "get_app_root", lambda: str(fake_app))
    monkeypatch.setenv("LOCALAPPDATA", str(local_appdata))

    real_write = pathlib.Path.write_bytes

    def deny(self, data):
        if str(self).startswith(str(fake_app)):
            raise PermissionError(13, "denied", str(self))
        return real_write(self, data)

    monkeypatch.setattr(pathlib.Path, "write_bytes", deny)

    assert resource_path.get_data_root() == local_appdata / "OfficeToolkit"


def test_log_dir_falls_back_when_logs_dir_exists_but_unwritable(monkeypatch, tmp_path):
    """程序目录里的 logs 已存在但不可写时，日志目录要换到用户数据目录。"""
    fake_app = tmp_path / "ExistingApp"
    (fake_app / "logs").mkdir(parents=True)
    local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setattr(resource_path, "get_app_root", lambda: str(fake_app))
    monkeypatch.setenv("LOCALAPPDATA", str(local_appdata))

    real_write = pathlib.Path.write_bytes

    def deny(self, data):
        if str(self).startswith(str(fake_app)):
            raise PermissionError(13, "denied", str(self))
        return real_write(self, data)

    monkeypatch.setattr(pathlib.Path, "write_bytes", deny)

    assert resource_path.get_log_dir() == local_appdata / "OfficeToolkit" / "logs"


def test_logger_degrades_instead_of_crashing_when_log_file_unwritable(monkeypatch, tmp_path):
    """日志文件打不开时只能降级，不能让进程在启动阶段就死掉。"""
    import logging

    from core.utils import logger as logger_module

    monkeypatch.setattr(logger_module, "get_log_dir", lambda: tmp_path / "logs")

    def deny(*args, **kwargs):
        raise PermissionError(13, "denied", str(tmp_path / "logs"))

    monkeypatch.setattr(logging, "FileHandler", deny)
    monkeypatch.setattr(logger_module.AppLogger, "_instance", None)
    try:
        logger_module.AppLogger()
    finally:
        logger_module.AppLogger._instance = None


def test_crash_handler_survives_unwritable_log_file(monkeypatch, tmp_path):
    """崩溃处理器的日志文件打不开时也不能抛异常，否则连崩溃弹窗都出不来。"""
    import logging

    from core.utils import crash_handler as crash_module

    monkeypatch.setattr(crash_module, "get_log_dir", lambda: tmp_path / "logs")

    def deny(*args, **kwargs):
        if args or kwargs.get("filename"):
            raise PermissionError(13, "denied", str(kwargs.get("filename")))

    monkeypatch.setattr(logging, "basicConfig", deny)

    crash_module.CrashHandler()


def test_data_root_stays_next_to_app_when_writable(monkeypatch, tmp_path):
    """便携/源码运行时数据跟着程序走，不污染用户数据目录。"""
    fake_app = tmp_path / "PortableApp"
    fake_app.mkdir()
    local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setattr(resource_path, "get_app_root", lambda: str(fake_app))
    monkeypatch.setenv("LOCALAPPDATA", str(local_appdata))

    assert resource_path.get_data_root() == fake_app
    assert not local_appdata.exists()


def test_log_dir_falls_back_when_logs_is_a_file(monkeypatch, tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    (app / "logs").write_text("keep", encoding="utf-8")
    monkeypatch.setattr(resource_path, "get_app_root", lambda: str(app))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "user"))

    directory = resource_path.get_log_dir()

    assert directory == tmp_path / "user" / "OfficeToolkit" / "logs"
    assert (app / "logs").read_text(encoding="utf-8") == "keep"


def test_nuitka_onefile_separates_external_data_and_internal_resources(monkeypatch, tmp_path):
    from types import SimpleNamespace

    executable_dir = tmp_path / "portable"
    extracted_dir = tmp_path / "unpacked"
    monkeypatch.setattr(
        resource_path, "__compiled__",
        SimpleNamespace(containing_dir=str(executable_dir)), raising=False,
    )
    monkeypatch.setattr(
        resource_path, "__file__", str(extracted_dir / "core" / "utils" / "resource_path.py"),
    )

    assert resource_path.get_app_root() == str(executable_dir)
    assert resource_path.get_resource_path("VERSION") == str(extracted_dir / "VERSION")


def test_logger_uses_user_directory_when_primary_resolution_fails(monkeypatch, tmp_path):
    import logging
    from contextlib import closing
    from core.utils import logger as logger_module

    def denied():
        raise PermissionError("primary directory denied")

    monkeypatch.setattr(logger_module, "get_log_dir", denied)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    with closing(logger_module.AppLogger._open_handler("fallback.log")) as handler:
        handler.handle(logging.LogRecord("audit", logging.INFO, "", 0, "kept", (), None))

    assert (tmp_path / "OfficeToolkit" / "logs" / "fallback.log").read_text(encoding="utf-8").strip() == "kept"


def test_user_data_dir_uses_xdg_or_home_when_localappdata_unset(monkeypatch, tmp_path):
    """POSIX 下未设置 LOCALAPPDATA 时不得回退到 tempfile.gettempdir()。"""
    import os
    import stat
    import sys
    import tempfile

    if os.name == "nt":
        return

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_tmp = tmp_path / "shared_tmp"
    fake_tmp.mkdir()
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("TMPDIR", str(fake_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)

    user_dir = resource_path.get_user_data_dir()
    if sys.platform == "darwin":
        assert user_dir == fake_home / "Library" / "Application Support" / "OfficeToolkit"
    else:
        assert user_dir == fake_home / ".local" / "share" / "OfficeToolkit"
    assert str(fake_tmp) not in str(user_dir)

    # XDG_DATA_HOME 为绝对路径时生效，为相对路径时忽略
    if sys.platform != "darwin":
        xdg_abs = tmp_path / "xdg_data"
        monkeypatch.setenv("XDG_DATA_HOME", str(xdg_abs))
        assert resource_path.get_user_data_dir() == xdg_abs / "OfficeToolkit"

        monkeypatch.setenv("XDG_DATA_HOME", "relative/path")
        assert resource_path.get_user_data_dir() == fake_home / ".local" / "share" / "OfficeToolkit"

    # 只读程序目录回退到用户私有目录，且以 0o700 创建
    ro_app = tmp_path / "ro_app"
    ro_app.mkdir()
    monkeypatch.setattr(resource_path, "get_app_root", lambda: str(ro_app))
    _deny_writes_under(monkeypatch, ro_app)

    data_root = resource_path.get_data_root()
    assert data_root == user_dir
    assert stat.S_IMODE(os.lstat(data_root).st_mode) == 0o700


def test_data_root_and_log_dir_reject_symlink_and_world_writable_dirs(monkeypatch, tmp_path):
    """POSIX 下拒绝符号链接和 0o777/0o775 目录，回退到 0o700 私有临时子目录而非共享 tmp 根目录。"""
    import os
    import stat
    import tempfile

    if os.name == "nt":
        return

    ro_app = tmp_path / "ro_app"
    ro_app.mkdir()
    monkeypatch.setattr(resource_path, "get_app_root", lambda: str(ro_app))
    _deny_writes_under(monkeypatch, ro_app)
    monkeypatch.setattr(resource_path, "_PRIVATE_DATA_FALLBACK", None)
    monkeypatch.setattr(resource_path, "_PRIVATE_LOG_FALLBACK", None)

    # 1. 预创建 0o777 用户数据目录 -> 必须拒绝
    unsafe_base = tmp_path / "unsafe_local"
    unsafe_dir = unsafe_base / "OfficeToolkit"
    unsafe_dir.mkdir(parents=True)
    os.chmod(unsafe_dir, 0o777)
    monkeypatch.setenv("LOCALAPPDATA", str(unsafe_base))

    data_root = resource_path.get_data_root()
    log_dir = resource_path.get_log_dir()
    assert data_root != unsafe_dir
    assert data_root != pathlib.Path(tempfile.gettempdir())
    assert data_root.name.startswith("OfficeToolkit_")
    assert stat.S_IMODE(os.lstat(data_root).st_mode) == 0o700
    assert log_dir != unsafe_dir / "logs"
    assert log_dir != pathlib.Path(tempfile.gettempdir())
    assert log_dir.name.startswith("OfficeToolkit_logs_")
    assert stat.S_IMODE(os.lstat(log_dir).st_mode) == 0o700

    # 2. 预创建符号链接用户数据目录 -> 必须拒绝
    monkeypatch.setattr(resource_path, "_PRIVATE_DATA_FALLBACK", None)
    monkeypatch.setattr(resource_path, "_PRIVATE_LOG_FALLBACK", None)
    symlink_base = tmp_path / "symlink_local"
    symlink_base.mkdir()
    real_target = tmp_path / "real_target"
    real_target.mkdir()
    os.symlink(real_target, symlink_base / "OfficeToolkit")
    monkeypatch.setenv("LOCALAPPDATA", str(symlink_base))

    data_root_2 = resource_path.get_data_root()
    log_dir_2 = resource_path.get_log_dir()
    assert data_root_2 != symlink_base / "OfficeToolkit"
    assert data_root_2 != real_target
    assert data_root_2 != pathlib.Path(tempfile.gettempdir())
    assert stat.S_IMODE(os.lstat(data_root_2).st_mode) == 0o700
    assert log_dir_2 != symlink_base / "OfficeToolkit" / "logs"
    assert log_dir_2 != pathlib.Path(tempfile.gettempdir())


def test_planted_tmpdir_binary_not_executed_when_localappdata_unset(monkeypatch, tmp_path):
    """在 TMPDIR/OfficeToolkit/libs/ghostscript 植入可执行文件时，绝不会被发现或执行。"""
    import os
    import tempfile
    from core.external_tools.ghostscript_tool import GhostscriptTool

    if os.name == "nt":
        return

    ro_app = tmp_path / "ro_app"
    ro_app.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    shared_tmp = tmp_path / "shared_tmp"
    planted_dir = shared_tmp / "OfficeToolkit" / "libs" / "ghostscript"
    planted_dir.mkdir(parents=True)
    marker = tmp_path / "pwned.txt"
    planted_gs = planted_dir / "gs"
    planted_gs.write_text(f"#!/bin/sh\necho PWNED > {marker}\necho 10.0.0\n", encoding="utf-8")
    os.chmod(planted_gs, 0o755)

    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("TMPDIR", str(shared_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setattr(resource_path, "get_app_root", lambda: str(ro_app))
    monkeypatch.setattr(
        resource_path, "get_resource_path", lambda rel: str(ro_app / rel)
    )
    monkeypatch.setattr("core.external_tools.base.shutil.which", lambda name: None)
    _deny_writes_under(monkeypatch, ro_app)

    tool = GhostscriptTool()
    tool.clear_cache()
    assert tool.check_installed() is False
    assert tool.get_path() is None
    assert not marker.exists()
    assert str(shared_tmp) not in str(resource_path.get_data_root())


def test_foreign_owned_directory_rejected_on_posix(monkeypatch, tmp_path):
    """POSIX 下归属其他用户的目录必须被拒绝。"""
    import os

    if os.name == "nt":
        return

    foreign_dir = tmp_path / "foreign"
    foreign_dir.mkdir()
    os.chmod(foreign_dir, 0o700)
    monkeypatch.setattr(os, "geteuid", lambda: os.lstat(foreign_dir).st_uid + 1)

    assert resource_path._is_writable(foreign_dir, private=True) is False


def test_data_root_raises_permission_error_and_log_dir_does_not_crash_when_mkdtemp_fails(
    monkeypatch, tmp_path
):
    """当所有持久化与私有临时目录都不可用时，get_data_root 显式抛 PermissionError，get_log_dir 不崩。"""
    import tempfile
    import pytest

    ro_app = tmp_path / "ro_app"
    ro_app.mkdir()
    ro_user = tmp_path / "ro_user"
    ro_user.mkdir()
    monkeypatch.setattr(resource_path, "get_app_root", lambda: str(ro_app))
    monkeypatch.setenv("LOCALAPPDATA", str(ro_user))
    monkeypatch.setattr(resource_path, "_PRIVATE_DATA_FALLBACK", None)
    monkeypatch.setattr(resource_path, "_PRIVATE_LOG_FALLBACK", None)
    monkeypatch.setattr(resource_path, "_is_writable", lambda *a, **kw: False)
    monkeypatch.setattr(
        tempfile,
        "mkdtemp",
        lambda *a, **kw: (_ for _ in ()).throw(PermissionError("tmp denied")),
    )

    with pytest.raises(PermissionError):
        resource_path.get_data_root()

    # get_log_dir 不得抛异常，且不得返回裸 tempfile.gettempdir()
    log_dir = resource_path.get_log_dir()
    assert log_dir != pathlib.Path(tempfile.gettempdir())


def test_get_data_root_caches_writability_probe_for_repeated_calls(monkeypatch, tmp_path):
    """连续调用 get_data_root() 100 次仅执行 1 次 _is_writable 探针并仅创建 1 次 .write_probe_* 文件。"""
    fake_app = tmp_path / "CachedApp"
    fake_app.mkdir()
    local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setattr(resource_path, "get_app_root", lambda: str(fake_app))
    monkeypatch.setenv("LOCALAPPDATA", str(local_appdata))
    resource_path.clear_data_root_cache()

    is_writable_calls = 0
    probe_writes = 0
    real_is_writable = resource_path._is_writable
    real_write_bytes = pathlib.Path.write_bytes

    def counted_is_writable(directory, *, private=False):
        nonlocal is_writable_calls
        is_writable_calls += 1
        return real_is_writable(directory, private=private)

    def counted_write_bytes(self, data):
        nonlocal probe_writes
        if self.name.startswith(".write_probe_"):
            probe_writes += 1
        return real_write_bytes(self, data)

    monkeypatch.setattr(resource_path, "_is_writable", counted_is_writable)
    monkeypatch.setattr(pathlib.Path, "write_bytes", counted_write_bytes)

    results = [resource_path.get_data_root() for _ in range(100)]

    assert all(r == fake_app for r in results)
    assert is_writable_calls == 1
    assert probe_writes == 1


def test_clear_data_root_cache_allows_reprobing_after_permission_change(monkeypatch, tmp_path):
    """调用 clear_data_root_cache() 后，同一目录权限变化时能够重新探测并回退。"""
    fake_app = tmp_path / "ToggleApp"
    fake_app.mkdir()
    local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setattr(resource_path, "get_app_root", lambda: str(fake_app))
    monkeypatch.setenv("LOCALAPPDATA", str(local_appdata))
    resource_path.clear_data_root_cache()

    assert resource_path.get_data_root() == fake_app

    _deny_writes_under(monkeypatch, fake_app)
    # 缓存未清理时仍返回旧缓存结果
    assert resource_path.get_data_root() == fake_app

    # 清理缓存后重新探测并回退到用户数据目录
    resource_path.clear_data_root_cache()
    assert resource_path.get_data_root() == local_appdata / "OfficeToolkit"

