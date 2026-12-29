import copy
import os
import json
import tempfile
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from collections.abc import Iterator
from typing import Any, Dict, Optional, Tuple
from core.utils.resource_path import get_data_root, get_resource_path
from core.utils.logger import AppLogger


_IMMUTABLE_TYPES = (str, int, float, bool, type(None))


def _clone_config(value: Any) -> Any:
    """深拷贝配置结构，确保实例隔离且不污染共享缓存。"""
    val_type = type(value)
    if val_type is dict:
        return {k: _clone_config(v) for k, v in value.items()}
    if val_type is list:
        return [_clone_config(item) for item in value]
    if val_type in _IMMUTABLE_TYPES:
        return value
    return copy.deepcopy(value)


class ConfigLoader:
    """配置加载器，支持分层配置和递归更新"""

    _lock = RLock()
    _cache: Dict[
        Tuple[Path, Path],
        Tuple[Tuple[int, int], Optional[Tuple[int, int]], Dict[str, Any]],
    ] = {}
    _path_cache: Dict[Tuple[Optional[str], str, Path], Tuple[Path, Path]] = {}

    @classmethod
    def clear_cache(cls) -> None:
        """清空进程级配置缓存。"""
        with cls._lock:
            cls._cache.clear()
            cls._path_cache.clear()

    @staticmethod
    def _file_signature(path: Path) -> Optional[Tuple[int, int]]:
        """返回文件 (st_mtime_ns, st_size) 签名；文件不存在或不可 stat 时返回 None。"""
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def __init__(self, config_dir: str = None):
        # 1. 确定默认配置文件路径 (只读，可能在EXE内部或源码目录)
        # 2. 确定用户配置文件路径 (读写，必须在可写位置)
        default_source = get_resource_path("config/default.json") if config_dir is None else config_dir
        data_root = get_data_root()
        path_key = (config_dir, default_source, data_root)
        paths = self._path_cache.get(path_key)
        if paths is None:
            default_path = Path(default_source) if config_dir is None else Path(config_dir) / "default.json"
            user_path = data_root / "config.json"
            paths = (default_path, user_path)
            self._path_cache[path_key] = paths
        self.default_config_path, self.user_config_path = paths

        self._own_config: Optional[Dict[str, Any]] = None
        self._shared_config: Optional[Dict[str, Any]] = None
        self._pending = {}
        self.load()

    @property
    def _config(self) -> Dict[str, Any]:
        if self._own_config is None:
            if self._shared_config is not None:
                self._own_config = _clone_config(self._shared_config)
            else:
                self._own_config = {}
        return self._own_config

    @_config.setter
    def _config(self, value: Dict[str, Any]) -> None:
        self._own_config = value
        self._shared_config = None

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with self._lock, open(self.user_config_path.with_suffix(".lock"), "a+b") as lock:
            lock.seek(0, os.SEEK_END)
            if lock.tell() == 0:
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                lock.seek(0)
                if os.name == "nt":
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock, fcntl.LOCK_UN)

    def load(self):
        """加载配置：默认配置 -> 用户配置覆盖"""
        cache_key = (self.default_config_path, self.user_config_path)
        default_sig = self._file_signature(self.default_config_path)
        user_sig = self._file_signature(self.user_config_path)

        cached = self._cache.get(cache_key)
        if cached is not None:
            cached_default_sig, cached_user_sig, cached_config = cached
            if (
                default_sig is not None
                and cached_default_sig == default_sig
                and cached_user_sig == user_sig
            ):
                self._shared_config = cached_config
                self._own_config = None
                return

        with self._locked():
            default_sig = self._file_signature(self.default_config_path)
            user_sig = self._file_signature(self.user_config_path)
            cached = self._cache.get(cache_key)
            if cached is not None:
                cached_default_sig, cached_user_sig, cached_config = cached
                if (
                    default_sig is not None
                    and cached_default_sig == default_sig
                    and cached_user_sig == user_sig
                ):
                    self._shared_config = cached_config
                    self._own_config = None
                    return
            self._load()

    def _load(self):
        # 1. 加载默认配置
        if not self.default_config_path.exists():
            raise FileNotFoundError(f"Default config not found at {self.default_config_path}")

        default_sig = self._file_signature(self.default_config_path)
        with open(self.default_config_path, 'r', encoding='utf-8') as f:
            default_config = json.load(f)

        # 2. 加载用户配置
        user_config = {}
        user_sig = self._file_signature(self.user_config_path)
        user_read_ok = True
        if user_sig is not None:
            try:
                with open(self.user_config_path, 'r', encoding='utf-8') as f:
                    user_config = json.load(f)
            except (OSError, json.JSONDecodeError) as e:
                AppLogger().warning(f"读取用户配置失败: {e}")
                user_read_ok = False

        # 3. 合并配置
        self._config = default_config
        self._update_recursive(self._config, user_config)

        if default_sig is not None and user_read_ok:
            cache_key = (self.default_config_path, self.user_config_path)
            self._cache[cache_key] = (default_sig, user_sig, _clone_config(self._config))

    def _update_recursive(self, target: Dict, source: Dict):
        """递归合并配置字典，确保新增的默认配置项不会被覆盖丢失"""
        for key, value in source.items():
            if key in target and isinstance(target[key], dict) and isinstance(value, dict):
                self._update_recursive(target[key], value)
            else:
                target[key] = value

    def has_user_key(self, key_path: str) -> bool:
        """判断用户 config.json 中是否显式定义了指定点号路径的键。"""
        if not self.user_config_path.exists():
            return False
        with self._locked():
            if not self.user_config_path.exists():
                return False
            try:
                with open(self.user_config_path, 'r', encoding='utf-8') as f:
                    user_config = json.load(f)
            except (OSError, json.JSONDecodeError):
                return False
        if not isinstance(user_config, dict):
            return False
        current: Any = user_config
        for key in key_path.split('.'):
            if not isinstance(current, dict) or key not in current:
                return False
            current = current[key]
        return True

    def get(self, key_path: str, default: Any = None) -> Any:
        """
        获取配置项，支持点号路径访问
        例如: config.get("pdf.compress.quality")
        """
        keys = key_path.split('.')
        value = self._own_config if self._own_config is not None else (self._shared_config or {})
        try:
            for key in keys:
                value = value[key]
            return _clone_config(value) if self._own_config is None else value
        except (KeyError, TypeError):
            return default

    def set(self, key_path: str, value: Any):
        """
        设置配置项，支持点号路径访问
        例如: config.set("pdf.compress.quality", "/ebook")
        """
        with self._lock:
            self._pending[key_path] = value
            self.save()

    def save(self):
        """在进程间锁内合并本实例修改的键，再原子替换配置。"""
        with self._locked():
            if not self._pending:
                return
            self._load()
            for key_path, value in self._pending.items():
                keys = key_path.split('.')
                target = self._config
                for key in keys[:-1]:
                    target = target.setdefault(key, {})
                target[keys[-1]] = value
            with tempfile.TemporaryDirectory(dir=self.user_config_path.parent) as staging:
                pending = Path(staging) / "config.json"
                with pending.open('w', encoding='utf-8') as f:
                    json.dump(self._config, f, indent=4, ensure_ascii=False)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(pending, self.user_config_path)
            self._pending.clear()
            default_sig = self._file_signature(self.default_config_path)
            user_sig = self._file_signature(self.user_config_path)
            if default_sig is not None:
                cache_key = (self.default_config_path, self.user_config_path)
                self._cache[cache_key] = (default_sig, user_sig, _clone_config(self._config))

    @property
    def all(self) -> Dict:
        """获取完整配置字典"""
        return self._config
