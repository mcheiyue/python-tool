import os
import platform
import subprocess
from typing import Optional
from .base import ExternalTool

class GhostscriptTool(ExternalTool):
    """Ghostscript PDF 处理引擎"""
    
    name = "ghostscript"
    executable_names = ("gswin64c.exe", "gswin32c.exe", "gs")
    supports_portable_uninstall = True
    display_name = "Ghostscript"
    description = "用于 PDF 压缩和处理的解释器"
    features = "提供 PDF 压缩功能"
    download_url = "https://ghostscript.com/releases/gsdnld.html"
    is_required = True  # PDF 压缩功能的核心依赖

    def _get_which_names(self):
        return ["gswin64c", "gswin32c"] if platform.system().lower() == "windows" else ["gs"]

    def _on_portable_found(self, exe_path: str) -> None:
        # GS_LIB 指向便携版的 lib 目录，供解释器加载资源文件
        lib_dir = os.path.join(os.path.dirname(exe_path), "lib")
        if os.path.exists(lib_dir):
            os.environ["GS_LIB"] = lib_dir

    def _find_system_fallback(self):
        if platform.system().lower() == "windows":
            return self._scan_windows_gs()
        return None

    def _scan_windows_gs(self):
        """扫描 Program Files 的 gs 版本目录（如 gs10.06.0），取最高版本。

        返回 (exe 路径, 版本字符串) 或 None。版本取自目录名，不 spawn 进程。
        """
        search_roots = [
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        ]

        latest_version = (0, 0)
        best_path = None
        best_ver_str = None

        for root in search_roots:
            gs_root = os.path.join(root, "gs")
            if not os.path.exists(gs_root):
                continue

            # 遍历 gs 目录下的版本文件夹 (如 gs10.06.0)
            try:
                for item in os.listdir(gs_root):
                    if not item.startswith("gs"):
                        continue
                    try:
                        ver_str = item[2:]  # 去掉 'gs'
                        version_tuple = tuple(map(int, ver_str.split('.')))
                    except Exception:
                        # 版号解析失败，跳过该版本
                        continue

                    # 检查 bin 目录下的 exe
                    bin_dir = os.path.join(gs_root, item, "bin")
                    exe_path = os.path.join(bin_dir, "gswin64c.exe")
                    if not os.path.exists(exe_path):
                        exe_path = os.path.join(bin_dir, "gswin32c.exe")

                    if os.path.exists(exe_path) and version_tuple > latest_version:
                        latest_version = version_tuple
                        best_path = exe_path
                        best_ver_str = ver_str
            except Exception:
                # 目录列举失败，跳过该根目录
                continue

        if best_path:
            return best_path, best_ver_str or ".".join(map(str, latest_version))
        return None

    def _get_version_from_exe(self, path: str) -> Optional[str]:
        """从 exe 获取版本号"""
        try:
            res = subprocess.run([path, "--version"], capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW if platform.system() == 'Windows' else 0)
            if res.returncode == 0:
                # Ghostscript 输出通常是 "10.03.1"
                return res.stdout.strip().split('\n')[0]
        except Exception as e:
            # 获取版本号失败（可能文件不存在或执行出错）
            pass
        return None
