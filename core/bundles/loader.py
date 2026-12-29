"""外部工具 zip 包加载器（预置包 / manifest 下载产物）。

模块沿革：core/plugin_loader.py → Tool Bundle (.mcy) 加载器 → 本模块。
按 ADR-0003 修订版（分发模型转向 Manifest + 预置包），签名体系整体退场：
信任锚是 plugins/manifest.json 中的 sha256，由 core/tools/downloader.py 在
下载时校验；本模块只做路径安全审查与解压。
"""
import os
import atexit
import shutil
import threading
import zipfile
import tempfile

from core.utils.logger import AppLogger


MAX_ZIP_ENTRIES = 10000
MAX_ZIP_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024  # 1 GiB
MAX_ZIP_COMPRESSION_RATIO = 100.0
MIN_ZIP_RATIO_CHECK_BYTES = 1024 * 1024  # 1 MiB
ZIP_EXTRACT_CHUNK_SIZE = 64 * 1024  # 64 KiB


class SecurityError(Exception):
    """zip 解压安全相关异常"""
    pass


class BundleLoader:
    _instance = None
    _instance_lock = threading.Lock()
    _temp_dirs = []
    MAX_ZIP_ENTRIES = MAX_ZIP_ENTRIES
    MAX_ZIP_UNCOMPRESSED_BYTES = MAX_ZIP_UNCOMPRESSED_BYTES
    MAX_ZIP_COMPRESSION_RATIO = MAX_ZIP_COMPRESSION_RATIO
    MIN_ZIP_RATIO_CHECK_BYTES = MIN_ZIP_RATIO_CHECK_BYTES
    ZIP_EXTRACT_CHUNK_SIZE = ZIP_EXTRACT_CHUNK_SIZE

    def __new__(cls):
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    instance = super(BundleLoader, cls).__new__(cls)
                    instance._init()
                    cls._instance = instance
        return cls._instance

    def _init(self):
        """初始化清理机制"""
        self.logger = AppLogger()
        self._temp_dirs = []
        self._temp_dirs_lock = threading.Lock()
        self._publish_locks_guard = threading.Lock()
        self._publish_locks = {}
        atexit.register(self.cleanup)
        self._clean_stale_temps()
        self.logger.info("BundleLoader 初始化完成")

    def _track_temp_dir(self, path: str):
        with self._temp_dirs_lock:
            self._temp_dirs.append(path)

    def _untrack_temp_dir(self, path: str):
        with self._temp_dirs_lock:
            try:
                self._temp_dirs.remove(path)
            except ValueError:
                pass

    def _get_publish_lock(self, subdir: str) -> threading.Lock:
        with self._publish_locks_guard:
            lock = self._publish_locks.get(subdir)
            if lock is None:
                lock = threading.Lock()
                self._publish_locks[subdir] = lock
            return lock

    def _clean_stale_temps(self):
        """只清理能确认所属进程已经退出的目录，保留活动和无法识别的会话。"""
        try:
            from core.utils.resource_path import get_data_root
            temp_root = os.path.join(get_data_root(), "libs", ".temp")

            if not os.path.isdir(temp_root):
                return
            for name in os.listdir(temp_root):
                parts = name.split("_", 2)
                if (len(parts) == 3 and parts[0] in ("session", "previous")
                        and parts[1].isdigit() and not self._process_exists(int(parts[1]))):
                    shutil.rmtree(os.path.join(temp_root, name), ignore_errors=True)
        except OSError as error:
            self.logger.warning(f"临时目录清理失败: {error}")

    @staticmethod
    def _process_exists(pid):
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                return ctypes.get_last_error() != 87
            kernel.CloseHandle(handle)
            return True
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def cleanup(self):
        """清理本次会话的临时目录"""
        with self._temp_dirs_lock:
            dirs = list(self._temp_dirs)
            self._temp_dirs.clear()
        for d in dirs:
            try:
                if os.path.exists(d):
                    shutil.rmtree(d, ignore_errors=True)
            except Exception:
                pass

    def _validate_member_paths(self, names, target_base):
        """路径审查：所有成员必须落在 target_base 内。"""
        target_base_abs = os.path.abspath(target_base)

        for name in names:
            member_path_abs = os.path.abspath(os.path.join(target_base, name))

            if not member_path_abs.startswith(target_base_abs + os.sep) and member_path_abs != target_base_abs:
                raise SecurityError(f"路径穿越攻击检测: {name}")

    def _safe_extract_zip(self, zip_file, target_base):
        """安全解压 ZIP：校验条目数、解压体积、压缩比、符号链接与路径穿越后流式写出。

        zip 没有 islnk 概念，符号链接只能从 external_attr 高位识别——
        不检查的话 Linux/macOS 构建的上游包可能带链接成员。
        同时禁止直接调用 extractall，改用分块流式解压以防范 Zip Bomb 耗尽磁盘。
        """
        infos = zip_file.infolist()
        if len(infos) > self.MAX_ZIP_ENTRIES:
            raise SecurityError(
                f"ZIP 条目数超出限制: {len(infos)} > {self.MAX_ZIP_ENTRIES}"
            )

        declared_total = sum(info.file_size for info in infos)
        if declared_total > self.MAX_ZIP_UNCOMPRESSED_BYTES:
            raise SecurityError(
                f"ZIP 声明解压总大小超出限制: {declared_total} > {self.MAX_ZIP_UNCOMPRESSED_BYTES}"
            )

        for info in infos:
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise SecurityError(f"符号链接成员被拒绝: {info.filename}")

        self._validate_member_paths([i.filename for i in infos], target_base)

        target_base_abs = os.path.abspath(target_base)
        total_written = 0
        chunk_size = self.ZIP_EXTRACT_CHUNK_SIZE

        for info in infos:
            dest_path = os.path.abspath(os.path.join(target_base, info.filename))
            if info.is_dir():
                os.makedirs(dest_path, exist_ok=True)
                continue
            if dest_path == target_base_abs:
                continue

            parent_dir = os.path.dirname(dest_path)
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)

            member_written = 0
            compressed_size = max(info.compress_size, 1)
            with zip_file.open(info, "r") as src, open(dest_path, "wb") as dst:
                while True:
                    chunk = src.read(chunk_size)
                    if not chunk:
                        break
                    member_written += len(chunk)
                    total_written += len(chunk)
                    if total_written > self.MAX_ZIP_UNCOMPRESSED_BYTES:
                        raise SecurityError(
                            f"ZIP 实际解压总大小超出限制: {total_written} > {self.MAX_ZIP_UNCOMPRESSED_BYTES}"
                        )
                    if (
                        member_written > self.MIN_ZIP_RATIO_CHECK_BYTES
                        and (member_written / compressed_size) > self.MAX_ZIP_COMPRESSION_RATIO
                    ):
                        ratio = member_written / compressed_size
                        raise SecurityError(
                            f"ZIP 成员压缩比异常（疑似 Zip Bomb）: {info.filename} "
                            f"({ratio:.1f}x > {self.MAX_ZIP_COMPRESSION_RATIO}x)"
                        )
                    dst.write(chunk)

            if os.name != "nt":
                perm = (info.external_attr >> 16) & 0o777
                if perm & 0o111:
                    os.chmod(dest_path, perm | 0o600)

    def extract_zip(self, zip_path, persistent=False, subdir=None, *, prepare=None):
        """安全解压上游官方 zip，返回解压目录。

        temporary → libs/.temp/session_<pid>_*（atexit 清理）；
        persistent → libs/<subdir>/，必须提供工具名，准备成功后替换旧目录。
        prepare 在发布目录前执行，可校验工具并写入来源信息；失败保留旧版。
        SecurityError 向外抛给调用方。

        解压后把「唯一顶层目录」的内容提升到目标根：官方 zip 顶层名带版本
        （pandoc-3.12.1/），不归一化的话持久模式会落到带版本号的目录，
        与发现链的 libs/<工具名>/ 布局不符，导致每次启动重复解压。
        """
        from core.utils.resource_path import get_data_root
        base = get_data_root()

        if persistent and (not subdir or subdir in (".", "..")
                           or any(character in subdir for character in "/\\:")):
            raise ValueError("持久安装必须提供单个工具目录名")
        staging = tempfile.mkdtemp(prefix=f"session_{os.getpid()}_", dir=self._temp_root())
        self._track_temp_dir(staging)
        try:
            with zipfile.ZipFile(zip_path) as zf:
                self._safe_extract_zip(zf, staging)
                names = zf.namelist()
            self._flatten_single_toplevel(staging, names)
            if prepare is not None:
                prepare(staging)
            if not persistent:
                return staging

            target_base = os.path.join(base, "libs", subdir)
            previous = None
            with self._get_publish_lock(subdir):
                if os.path.exists(target_base):
                    previous = tempfile.mkdtemp(prefix=f"previous_{os.getpid()}_", dir=self._temp_root())
                    self._track_temp_dir(previous)
                    os.rmdir(previous)
                    os.replace(target_base, previous)
                try:
                    os.replace(staging, target_base)
                except OSError:
                    if previous is not None:
                        os.replace(previous, target_base)
                        self._untrack_temp_dir(previous)
                    raise
            if previous is not None:
                shutil.rmtree(previous, ignore_errors=True)
                if not os.path.exists(previous):
                    self._untrack_temp_dir(previous)
            self._untrack_temp_dir(staging)
            return target_base
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            if not os.path.exists(staging):
                self._untrack_temp_dir(staging)
            raise

    @staticmethod
    def _flatten_single_toplevel(target_base, names):
        """zip 唯一顶层是目录时，把其内容提升到 target_base（抹掉版本名层）。"""
        tops = {n.split('/')[0].split('\\')[0] for n in names if n.strip('/')}
        if len(tops) != 1:
            return
        root = tops.pop()
        root_dir = os.path.join(target_base, root)
        if not os.path.isdir(root_dir):
            return
        for entry in os.listdir(root_dir):
            shutil.move(os.path.join(root_dir, entry),
                        os.path.join(target_base, entry))
        os.rmdir(root_dir)

    def _temp_root(self) -> str:
        """libs/.temp 根目录（临时解压与下载暂存共用），不存在则创建。"""
        from core.utils.resource_path import get_data_root
        root = os.path.join(get_data_root(), "libs", ".temp")
        if not os.path.exists(root):
            os.makedirs(root, exist_ok=True)
        return root


# 全局单例
loader = BundleLoader()
