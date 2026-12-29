import os
import stat
import sys
import tempfile
from pathlib import Path
from threading import RLock
from typing import Dict, Optional, Tuple
from uuid import uuid4

_PRIVATE_DATA_FALLBACK: Optional[Path] = None
_PRIVATE_LOG_FALLBACK: Optional[Path] = None
_DATA_ROOT_LOCK = RLock()
_DATA_ROOT_CACHE: Dict[Tuple[str, Path], Path] = {}
_RESOURCE_BASE_CACHE: Dict[str, str] = {}
_RESOURCE_PATH_CACHE: Dict[Tuple[str, str], str] = {}
_USER_DATA_DIR_CACHE: Dict[Tuple[Optional[str], Optional[str], Optional[str], Optional[str]], Path] = {}


def clear_data_root_cache() -> None:
    """清空 get_data_root() 的进程级解析缓存（供测试在调整目录权限后重置）。"""
    with _DATA_ROOT_LOCK:
        _DATA_ROOT_CACHE.clear()
        _USER_DATA_DIR_CACHE.clear()


def _get_resource_base() -> str:
    file_path = __file__
    base = _RESOURCE_BASE_CACHE.get(file_path)
    if base is None:
        base = str(Path(file_path).resolve().parents[2])
        _RESOURCE_BASE_CACHE[file_path] = base
    return base


def get_app_root():
    """
    获取应用程序根目录（用户可访问的外部数据目录）
    - 开发环境：项目根目录
    - Nuitka Onefile：真实 EXE 所在目录（非临时解压目录）
    - Nuitka Standalone：EXE 所在目录
    """
    compiled = globals().get('__compiled__')
    if compiled is not None:
        return os.path.abspath(compiled.containing_dir)
    return _get_resource_base()


def get_resource_path(relative_path):
    """
    获取内部资源的绝对路径 (如图标、UI文件)
    - 开发环境：项目根目录/relative_path
    - Nuitka Onefile：临时解压目录/relative_path
    """
    base = _get_resource_base()
    key = (base, relative_path)
    cached = _RESOURCE_PATH_CACHE.get(key)
    if cached is not None:
        return cached
    resolved = os.path.normpath(os.path.join(base, relative_path))
    _RESOURCE_PATH_CACHE[key] = resolved
    return resolved


def get_user_data_dir() -> Path:
    """获取平台特定的用户私有数据目录，永不回退到共享临时目录。"""
    local_appdata = os.environ.get("LOCALAPPDATA")
    xdg_data_home = os.environ.get("XDG_DATA_HOME")
    home_env = os.environ.get("HOME")
    userprofile_env = os.environ.get("USERPROFILE")
    env_key = (local_appdata, xdg_data_home, home_env, userprofile_env)
    cached = _USER_DATA_DIR_CACHE.get(env_key)
    if cached is not None:
        return cached

    if local_appdata and Path(local_appdata).is_absolute():
        base = Path(local_appdata)
    elif os.name == "nt":
        base = Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        if xdg_data_home and Path(xdg_data_home).is_absolute():
            base = Path(xdg_data_home)
        else:
            base = Path.home() / ".local" / "share"
    resolved = base / "OfficeToolkit"
    _USER_DATA_DIR_CACHE[env_key] = resolved
    return resolved


def _is_trusted_dir_stat(st: os.stat_result) -> bool:
    """验证已存在目录不是符号链接，且在 POSIX 下归当前用户所有且不可被组/其他用户写入。"""
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return False
    if os.name != "nt":
        if st.st_uid != os.geteuid():
            return False
        if stat.S_IMODE(st.st_mode) & 0o022:
            return False
    return True


def _is_trusted_existing_dir(directory: Path) -> bool:
    """若目录已存在，检查其是否可信；不存在返回 True（允许后续安全创建）。"""
    try:
        st = os.lstat(directory)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return _is_trusted_dir_stat(st)


def _is_writable(directory: Path, *, private: bool = False) -> bool:
    """安全检查并真实写探针文件判断目录可信且可写。

    - 拒绝符号链接、非目录、POSIX 下的非当前用户所有目录及组/全局可写目录。
    - 新建用户私有目录时在 POSIX 下设置 0o700 权限。
    - 不能仅用 mkdir 判断：目录已存在时 mkdir(exist_ok=True) 是空操作，
      在只读目录里也会“成功”，随后写日志才抛 PermissionError。
    """
    try:
        existed = True
        try:
            st = os.lstat(directory)
        except FileNotFoundError:
            existed = False
        else:
            if not _is_trusted_dir_stat(st):
                return False

        if not existed and directory.parent.is_symlink():
            return False

        if private and os.name != "nt" and not existed:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(directory, 0o700)
        else:
            directory.mkdir(parents=True, exist_ok=True)

        st_after = os.lstat(directory)
        if not _is_trusted_dir_stat(st_after):
            return False

        probe = directory / f".write_probe_{uuid4().hex}"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def _is_in_current_tempdir(path: Path) -> bool:
    try:
        return os.path.samefile(path.parent, tempfile.gettempdir())
    except OSError:
        return False


def _get_private_temp_dir(prefix: str, cache_attr: str) -> Path:
    """创建或复用当前进程私有的 0o700 临时目录，绝不返回共享临时根目录。"""
    cached: Optional[Path] = globals().get(cache_attr)
    if cached is not None and _is_in_current_tempdir(cached) and _is_writable(cached, private=True):
        return cached

    created = Path(tempfile.mkdtemp(prefix=prefix))
    if os.name != "nt":
        os.chmod(created, 0o700)
    if not _is_writable(created, private=True):
        raise PermissionError(f"无法验证私有临时目录安全性: {created}")
    globals()[cache_attr] = created
    return created


def get_data_root() -> Path:
    """可写且可信的数据根目录（config.json / libs 等放这里）。

    程序目录可信且可写则用它（源码运行、Portable、单文件版：数据跟着程序走）；
    装到只读目录时回退到用户私有数据目录；若均不可用，则创建 0o700 私有临时子目录，
    绝不返回共享的 tempfile.gettempdir()。
    结果按 (Path(get_app_root()), get_user_data_dir()) 进行进程级缓存。
    """
    app_root_raw = os.fspath(get_app_root())
    user_data = get_user_data_dir()
    cache_key = (app_root_raw, user_data)

    cached = _DATA_ROOT_CACHE.get(cache_key)
    if cached is not None:
        return cached

    with _DATA_ROOT_LOCK:
        cached = _DATA_ROOT_CACHE.get(cache_key)
        if cached is not None:
            return cached

        app_root = Path(app_root_raw)
        if _is_writable(app_root, private=False):
            resolved = app_root
        elif _is_writable(user_data, private=True):
            resolved = user_data
        else:
            try:
                resolved = _get_private_temp_dir("OfficeToolkit_", "_PRIVATE_DATA_FALLBACK")
            except OSError as exc:
                raise PermissionError(f"无法找到或创建可信的可写数据目录: {exc}") from exc

        _DATA_ROOT_CACHE[cache_key] = resolved
        return resolved


def get_log_dir() -> Path:
    """日志目录：候选按「程序目录 → 用户私有数据目录 → 私有临时目录」逐个验证试写。

    日志目录拿不到可写位置时绝不能抛异常——日志/崩溃处理器的初始化一旦失败，
    控制台又是禁用的，用户看到的就是「双击后毫无反应」。
    """
    for base, is_private in ((Path(get_app_root()), False), (get_user_data_dir(), True)):
        if not _is_trusted_existing_dir(base):
            continue
        if is_private and not base.exists():
            if not _is_writable(base, private=True):
                continue
        logs = base / "logs"
        if _is_writable(logs, private=is_private):
            return logs
    try:
        return _get_private_temp_dir("OfficeToolkit_logs_", "_PRIVATE_LOG_FALLBACK")
    except OSError:
        return get_user_data_dir() / "logs"
