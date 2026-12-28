import os
import sys
import shutil
import platform
import subprocess
from typing import Optional
from .base import ExternalTool

class LibreOfficeTool(ExternalTool):
    """LibreOffice 办公套件检测工具"""
    
    name = "libreoffice"
    executable_names = ("soffice.exe", "soffice.com") if os.name == "nt" else ("soffice", "libreoffice")
    portable_subdirs = ("program", "")
    display_name = "LibreOffice"
    description = "开源办公套件，可作为 Microsoft Office 的免费替代品"
    features = "支持 Word、Excel、PowerPoint 文档转换和处理"
    download_url = "https://www.libreoffice.org/download/download/"
    is_required = False  # Office 转换的可选依赖
    
    _cache = None

    def check_installed(self) -> bool:
        return self._find()["found"]
    
    def get_version(self) -> Optional[str]:
        return self._find()["version"]
    
    def get_path(self) -> Optional[str]:
        return self._find()["path"]

    def get_source(self) -> Optional[str]:
        return self._find()["source"]

    def _find(self) -> dict:
        """查找 LibreOffice 安装路径 (带缓存)

        发现链：便携目录 → 上游包装配（预置 zip/manifest）→ PATH → 平台固定路径。
        步骤 1-3 在基类 ExternalTool._resolve_executable；步骤 4 为 LO 特有。
        """
        with self._get_lock():
            if self._cache is not None:
                return self._cache

        result = {
            "found": False,
            "path": None,
            "version": None,
            "source": None
        }
        
        # 0. 如果已禁用，直接返回未找到
        if self.is_disabled:
            return result
        
        system = platform.system().lower()
        # 1-3. 便携目录（program/ 子目录优先）/ 上游包装配 / PATH
        path, source = self._resolve_executable(
            self.executable_names, portable_subdirs=self.portable_subdirs
        )

        # 4. 平台特定的常见安装位置
        if not path:
            path = self._search_system_paths()
            source = "system" if path else None

        if path:
            result.update(
                found=True,
                path=path,
                source=source,
                version=self.probe_version(path),
            )

        with self._get_lock():
            self._cache = result
        return result

    def _search_system_paths(self):
        """平台常见安装位置（步骤 4，路径表差异大故不入基类）。"""
        system = platform.system().lower()

        if system == 'windows':
            # Windows 常见安装路径
            search_paths = [
                # 标准安装路径
                r"C:\Program Files\LibreOffice\program\soffice.exe",
                r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
            ]
            
            # 也检查环境变量中的路径
            program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
            program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
            
            search_paths.extend([
                os.path.join(program_files, "LibreOffice", "program", "soffice.exe"),
                os.path.join(program_files_x86, "LibreOffice", "program", "soffice.exe"),
            ])
            
        elif system == 'darwin':
            # macOS 应用程序路径
            search_paths = [
                "/Applications/LibreOffice.app/Contents/MacOS/soffice",
                os.path.expanduser("~/Applications/LibreOffice.app/Contents/MacOS/soffice"),
            ]
            
        else:
            # Linux 常见安装路径
            search_paths = [
                "/usr/bin/soffice",
                "/usr/bin/libreoffice",
                "/usr/local/bin/soffice",
                "/usr/local/bin/libreoffice",
                "/opt/libreoffice/program/soffice",
            ]

        for path in search_paths:
            if os.path.exists(path):
                return path
        return None

    def _get_version_from_exe(self, path: str) -> Optional[str]:
        """从可执行文件获取 LibreOffice 版本号"""
        try:
            # LibreOffice 使用 --version 参数
            startupinfo = None
            creationflags = 0
            
            if platform.system() == 'Windows':
                # Windows: 隐藏控制台窗口
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                creationflags = subprocess.CREATE_NO_WINDOW
            
            result = subprocess.run(
                [path, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                startupinfo=startupinfo,
                creationflags=creationflags
            )
            
            if result.returncode == 0:
                # LibreOffice 输出格式示例:
                # "LibreOffice 7.6.4.1 30(Build:1)"
                # "LibreOffice 24.2.0.0.alpha0+ 02b2acce88a210515b4a5bb2e46cbfb63fe97d0c"
                output = result.stdout.strip()
                
                # 尝试提取版本号
                if "LibreOffice" in output:
                    parts = output.split()
                    # 通常版本号是第二个词
                    if len(parts) >= 2:
                        version = parts[1]
                        # 去除可能的 alpha/beta 后缀
                        version = version.split('.alpha')[0].split('.beta')[0].split('.rc')[0]
                        return version
                
                # 如果格式不符合预期，返回整行
                return output.split('\n')[0]
                
        except subprocess.TimeoutExpired:
            # 版本检测超时
            pass
        except Exception as e:
            # 其他错误（如文件不存在、权限不足等）
            pass
        
        return None

    def get_program_dir(self) -> Optional[str]:
        """获取 LibreOffice 程序目录（用于查找其他组件）"""
        exe_path = self.get_path()
        if not exe_path:
            return None
        
        # Windows: soffice.exe 在 program 目录下
        # Linux/Mac: 可能在 bin 或 MacOS 目录下
        return os.path.dirname(exe_path)
