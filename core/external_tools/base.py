from abc import ABC
from typing import Optional, Dict, Any, Callable, List, Tuple
import os
import shutil
import sys
import threading

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from core import task_registry
from core.task_registry import ManagedThread
from core.utils.logger import AppLogger

_LOCK_INIT_GUARD = threading.Lock()


class _StatusResolver(ManagedThread):
    """工具的常驻状态解析线程：run() 一次解析，结果扇出给所有等待中的回调。

    线程由工具持有（不随调用结束回收），因此不存在"运行中被析构"的致命错误；
    调用方只需传回调，无需持有线程引用。
    """

    resolved = pyqtSignal(object)

    def __init__(self, tool: "ExternalTool"):
        super().__init__()
        self._tool = tool
        self._waiters: List[Callable[[Optional[Dict[str, Any]]], None]] = []
        self._waiters_lock = threading.Lock()
        self.finished.connect(self._restart_pending)

    def _restart_pending(self):
        with self._waiters_lock:
            if task_registry.registry.closing:
                self._waiters.clear()
                return
            pending = bool(self._waiters)
        if pending and not self.isRunning():
            self.start()

    def add_callback(self, callback: Callable[[Optional[Dict[str, Any]]], None]):
        with self._waiters_lock:
            self._waiters.append(callback)

    def run(self):
        try:
            if self.isInterruptionRequested():
                return
            result = self._tool.get_status_info()
        except Exception:
            result = None
        if not self.isInterruptionRequested():
            self.resolved.emit(result)

    def _fan_out(self, result):
        with self._waiters_lock:
            waiters, self._waiters = self._waiters, []
        if task_registry.registry.closing:
            return
        for callback in waiters:
            try:
                callback(result)
            except Exception:
                pass


class _InstallSignals(QObject):
    """一键安装的结果回传：progress(已下载字节, 总字节或 None)，
    finished(是否装上, 版本字符串)。跨线程排队回主线程。"""
    progress = pyqtSignal(int, object)
    finished = pyqtSignal(bool, object)


class _ToolInstallWorker(ManagedThread):
    """工具安装工作线程：下载（带进度/取消）+ 安全解压 + 重新探测版本。

    与 _StatusResolver 的分工：这是「安装」动作（用户显式触发、有进度），
    resolver 是「发现」动作（页面加载时自动触发）。调用方（界面）必须持有
    本对象直到 finished——运行中的 QThread 被回收会直接崩进程。
    """

    def __init__(self, tool, parent=None):
        previous = getattr(tool, "_install_worker", None)
        if previous is not None and previous.isRunning():
            raise RuntimeError(f"{tool.display_name} 正在安装")
        previous_uninstall = getattr(tool, "_uninstall_worker", None)
        if previous_uninstall is not None and previous_uninstall.isRunning():
            raise RuntimeError(f"{tool.display_name} 正在卸载")
        super().__init__(parent)
        self._tool = tool
        self.signals = _InstallSignals()
        self._cancelled = False
        tool._install_worker = self
        self.finished.connect(self._release)

    def _release(self):
        if self._tool._install_worker is self:
            self._tool._install_worker = None

    def cancel(self):
        self._cancelled = True
        super().cancel()

    def run(self):
        logger = AppLogger()
        try:
            extracted = self._tool._install_from_package(
                self._tool.executable_names, self._tool.portable_subdirs,
                on_progress=lambda d, t: self.signals.progress.emit(d, t),
                should_cancel=lambda: self._cancelled,
            )
            if not extracted or self._cancelled:
                self.signals.finished.emit(False, None)
                return
            self._tool.clear_cache()
            info = self._tool._find()
            self.signals.finished.emit(bool(info.get("found")), info.get("version"))
        except Exception as e:
            logger.error(f"安装 {self._tool.name} 失败: {e}")
            self.signals.finished.emit(False, None)


class _UninstallSignals(QObject):
    """后台卸载的结果回传：finished(是否卸载成功)。跨线程排队回主线程。"""
    finished = pyqtSignal(bool)


class _ToolUninstallWorker(ManagedThread):
    """工具卸载工作线程：后台执行 manager.uninstall_tool 并回传结果。"""

    def __init__(self, manager, tool, parent=None):
        previous_install = getattr(tool, "_install_worker", None)
        if previous_install is not None and previous_install.isRunning():
            raise RuntimeError(f"{tool.display_name} 正在安装")
        previous_uninstall = getattr(tool, "_uninstall_worker", None)
        if previous_uninstall is not None and previous_uninstall.isRunning():
            raise RuntimeError(f"{tool.display_name} 正在卸载")
        super().__init__(parent)
        self._manager = manager
        self._tool = tool
        self.signals = _UninstallSignals()
        tool._uninstall_worker = self
        self.finished.connect(self._release)

    def _release(self):
        if getattr(self._tool, "_uninstall_worker", None) is self:
            self._tool._uninstall_worker = None

    def run(self):
        logger = AppLogger()
        try:
            success = bool(self._manager.uninstall_tool(self._tool.name))
            self.signals.finished.emit(success)
        except Exception as e:
            logger.error(f"卸载 {self._tool.name} 失败: {e}")
            self.signals.finished.emit(False)


class ExternalTool(ABC):
    """外部工具抽象基类"""
    
    # 唯一标识符 (例如: 'pandoc', 'ghostscript')
    name: str = ""
    
    # 显示名称 (例如: 'Pandoc')
    display_name: str = ""
    
    # 功能描述
    description: str = ""
    
    # 功能用途说明（用于界面提示）
    features: str = ""
    
    # 官方下载地址
    download_url: str = ""
    
    # 是否是应用程序的核心依赖
    is_required: bool = False
    
    # 引用管理器实例
    _manager = None
    executable_names = ()
    which_names = None
    portable_subdirs = ("",)
    supports_portable_uninstall: bool = False
    _cache: Optional[Dict[str, Any]] = None

    def __new__(cls, *args, **kwargs):
        instance = super().__new__(cls)
        instance._lock = threading.RLock()
        instance._cache = None
        return instance

    def _get_lock(self) -> threading.RLock:
        """获取当前工具实例的独立锁，仅用于保护内存缓存与状态更新。"""
        lock = getattr(self, "_lock", None)
        if lock is None:
            with _LOCK_INIT_GUARD:
                lock = getattr(self, "_lock", None)
                if lock is None:
                    lock = threading.RLock()
                    self._lock = lock
        return lock

    def clear_cache(self):
        """清除缓存，强制重新检测"""
        with self._get_lock():
            if hasattr(self, '_cache'):
                self._cache = None

    def probe_version(self, exe_path: str) -> Optional[str]:
        """带缓存的版本探测：按 (mtime, size) 指纹命中则跳过子进程。

        每次 spawn 子进程取版本是可观开销（LibreOffice 达秒级），而进程内
        _find() 已缓存一次，真正的浪费发生在「每次应用启动都重新探测」。
        缓存写用户配置的 dependencies.tool_version_cache，文件一变即失效；
        不含路径——temporary 模式每次解压到新的 session 目录，按路径匹配
        将使缓存永不命中。配置不可用（缺 default.json 等）时退回无缓存探测。
        """
        try:
            st = os.stat(exe_path)
            fingerprint = [int(st.st_mtime), int(st.st_size)]
        except OSError:
            fingerprint = None

        cache = {}
        config = None
        try:
            config = self._version_cache_config()
            cache = config.get("dependencies.tool_version_cache", {}) or {}
        except Exception:
            config = None

        entry = cache.get(self.name) if isinstance(cache, dict) else None
        # 只按指纹（mtime+size）匹配：temporary 模式每次启动都解压到新的
        # session_xxxx 目录，按路径匹配会让缓存永远不命中（实测跨启动零命中）。
        if fingerprint and isinstance(entry, dict) and entry.get("fp") == fingerprint:
            return entry.get("version")

        try:
            version = self._get_version_from_exe(exe_path)
        except Exception:
            return None

        if config is not None and fingerprint is not None and version is not None:
            try:
                config.set(f"dependencies.tool_version_cache.{self.name}",
                           {"path": exe_path, "fp": fingerprint, "version": version})
            except OSError as error:
                AppLogger().warning(f"保存 {self.name} 版本缓存失败: {error}")
        return version

    @staticmethod
    def _version_cache_config():
        from config.loader import ConfigLoader
        return ConfigLoader()

    def _get_version_from_exe(self, path: str) -> Optional[str]:
        """子类实现：spawn 一次子进程取版本号。基类返回 None。"""
        return None

    @staticmethod
    def _exe_in_dirs(base_dir: str, exe_names, subdirs=("",)) -> Optional[str]:
        """在 base_dir 的若干子目录中按序查找可执行文件，返回首个存在的完整路径。"""
        for sub in subdirs:
            directory = os.path.join(base_dir, sub) if sub else base_dir
            for exe_name in exe_names:
                candidate = os.path.join(directory, exe_name)
                if os.path.isfile(candidate):
                    return candidate
        return None

    def _resolve_executable(self, exe_names, which_names=None,
                            portable_subdirs=("",), on_portable=None):
        """发现链步骤 1-3：便携目录 → 上游包装配（预置 zip/manifest）→ PATH。

        返回 (路径, source)，source 取值为 "portable"/"env"/None。
        步骤 4（平台系统路径）各工具差异大（gs 版本目录扫描 / LO 固定路径 /
        pandoc 无），由调用方自行追加。
        on_portable(exe_path) 在便携命中时回调（gs 借它注入 GS_LIB）。
        """
        from core.tools.package_store import PackageStore
        store = PackageStore()
        with self._get_lock():
            prepared = getattr(self, "_package_dir", None)
            prepared_identity = getattr(self, "_package_identity", None)
        prepared_exe = self._exe_in_dirs(prepared, exe_names, portable_subdirs) if prepared else None
        if prepared_exe and prepared_identity == store.source_identity(self.name):
            found = prepared_exe
        else:
            tool_dir = os.path.join(self.get_libs_path(), self.name)
            found = self._exe_in_dirs(tool_dir, exe_names, portable_subdirs)
            if not found or not store.is_current(tool_dir, self.name):
                found = self._install_from_package(exe_names, portable_subdirs) or found or prepared_exe
        if found:
            if on_portable:
                on_portable(found)
            return found, "portable"

        for exe_name in (which_names or exe_names):
            path = shutil.which(exe_name)
            if path:
                return path, "env"
        return None, None

    def _install_from_package(self, exe_names, portable_subdirs, *, on_progress=None, should_cancel=None):
        """从上游官方包装配可执行文件：预置 zip 优先，manifest 下载兜底。

        全部失败（无 zip/manifest/网络/校验）静默降级返回 None，由调用方继续
        回退到 PATH——网络问题不阻塞发现链。
        """
        from core.tools.package_store import PackageStore

        if should_cancel is None:
            should_cancel = QThread.currentThread().isInterruptionRequested
        try:
            from config.loader import ConfigLoader
            persistent = ConfigLoader().get(
                "app.plugin_mode", "persistent") == "persistent"
        except Exception:
            # 配置完全不可用时走安全回退：不落持久文件，避免污染真实 libs/
            persistent = False

        store = PackageStore()
        extracted = store.install(
            self.name, persistent=persistent,
            on_progress=on_progress, should_cancel=should_cancel,
            validate=lambda directory: self._exe_in_dirs(directory, exe_names, portable_subdirs) is not None,
        )
        if extracted:
            identity = store.source_identity(self.name)
            exe_path = self._exe_in_dirs(extracted, exe_names, portable_subdirs)
            with self._get_lock():
                self._package_dir = extracted
                self._package_identity = identity
            return exe_path
        return None

    @property
    def is_disabled(self) -> bool:
        """检查工具是否被禁用"""
        if self._manager:
            return self._manager.is_tool_disabled(self.name)
        return False

    def _get_which_names(self):
        """返回在 PATH 中查找时使用的可执行文件名；返回 None 时复用 executable_names。"""
        return self.which_names

    def _on_portable_found(self, exe_path: str) -> None:
        """便携目录命中可执行文件后的回调钩子（例如注入环境变量）。"""
        pass

    def _find_system_fallback(self) -> Optional[Tuple[str, Optional[str]]]:
        """步骤 4：平台系统路径回退钩子。

        返回 (exe_path, pre_parsed_version) 或 None。
        pre_parsed_version 非 None 时直接使用并跳过 probe_version；
        为 None 时由 _find() 调用 probe_version(exe_path)。
        """
        return None

    def _find(self) -> dict:
        """查找工具安装路径 (带缓存)

        发现链：便携目录 → 上游包装配（预置 zip/manifest）→ PATH → 子类系统路径回退。
        """
        with self._get_lock():
            if self._cache is not None:
                return self._cache

        result = {
            "found": False,
            "path": None,
            "version": None,
            "source": None,
        }

        # 0. 如果已禁用，直接返回未找到 (防止自动解压)
        if self.is_disabled:
            return result

        # 1-3. 便携目录 / 上游包装配 / PATH
        path, source = self._resolve_executable(
            self.executable_names,
            which_names=self._get_which_names(),
            portable_subdirs=self.portable_subdirs,
            on_portable=self._on_portable_found,
        )

        version = None
        # 4. 平台系统路径回退（子类按需覆盖）
        if not path:
            fallback = self._find_system_fallback()
            if fallback:
                path, version = fallback
                source = "system"

        if path:
            result.update(
                found=True,
                path=path,
                source=source,
                version=version if version is not None else self.probe_version(path),
            )

        with self._get_lock():
            self._cache = result
        return result

    def check_installed(self) -> bool:
        """检查工具是否已安装"""
        return self._find()["found"]

    def uninstall(self) -> bool:
        """卸载工具（删除便携版安装目录，需子类显式启用 supports_portable_uninstall）"""
        if not self.supports_portable_uninstall:
            return False

        # 1. 直接在 libs/<name> 下定位便携可执行文件，不触发 check_installed / 版本探测 / 重新解压
        tool_dir = os.path.join(self.get_libs_path(), self.name)
        exe_path = self._exe_in_dirs(tool_dir, self.executable_names, self.portable_subdirs)
        if not exe_path:
            return False

        # 2. 确定卸载目录 (exe 所在目录)
        install_dir = os.path.dirname(exe_path)

        # 3. 安全检查：必须在 libs 目录下
        libs_path = os.path.abspath(self.get_libs_path())
        abs_install_dir = os.path.abspath(install_dir)

        try:
            is_within_libs = os.path.commonpath([libs_path, abs_install_dir]) == libs_path
        except ValueError:
            is_within_libs = False

        if not is_within_libs or abs_install_dir == libs_path:
            print(f"Refusing to uninstall external directory: {abs_install_dir}")
            return False

        try:
            # 4. 删除目录并在锁保护下清理缓存与包目录状态
            shutil.rmtree(install_dir)
            with self._get_lock():
                self._cache = None
                self._package_dir = None
                self._package_identity = None
            return True
        except Exception as e:
            print(f"{self.display_name or self.name} uninstall failed: {e}")
            return False

    def get_version(self) -> Optional[str]:
        """获取已安装版本"""
        return self._find()["version"]

    def get_path(self) -> Optional[str]:
        """获取可执行文件路径"""
        return self._find()["path"]

    def get_source(self) -> Optional[str]:
        """获取安装来源 (portable/system/env)"""
        return self._find()["source"]

    # 别名，为了更好的语义兼容性
    def is_available(self) -> bool:
        return self.check_installed() and not self.is_disabled
        
    def get_executable_path(self) -> Optional[str]:
        if self.is_disabled:
            return None
        return self.get_path()

    def refresh_status_async(self, callback: Callable[[Optional[Dict[str, Any]]], None]):
        """后台刷新工具状态，完成后 callback(status) 在主线程被调用。

        状态解析可能触发上游包的下载与解压（秒级至数十秒），因此不能在 UI 线程
        同步调用 check_installed()/get_path()；本方法是唯一入口。status 形如
        get_status_info()。解析进行中再次调用会复用同一次结果（回调排队扇出），
        线程由工具持有，调用方无需（也不应）保存线程引用。
        """
        if task_registry.registry.closing:
            return None
        with self._get_lock():
            resolver = getattr(self, "_resolver", None)
            if resolver is None:
                resolver = _StatusResolver(self)
                resolver.resolved.connect(resolver._fan_out)
                self._resolver = resolver

        resolver.add_callback(callback)
        if not resolver.isRunning():
            resolver.start()
        return resolver
        
    def get_status_info(self) -> Dict[str, Any]:
        """获取工具状态信息"""
        installed = self.check_installed()
        return {
            "name": self.name,
            "display_name": self.display_name,
            "description": self.description,
            "features": self.features,
            "installed": installed,
            "disabled": self.is_disabled,
            "version": self.get_version() if installed else None,
            "path": self.get_path() if installed else None,
            "source": self.get_source() if installed else None,
            "download_url": self.download_url,
            "is_required": self.is_required
        }

    @staticmethod
    def get_libs_path() -> str:
        """获取便携 libs 目录路径（必须可写，见 get_data_root）"""
        from core.utils.resource_path import get_data_root
        return os.path.join(get_data_root(), "libs")
