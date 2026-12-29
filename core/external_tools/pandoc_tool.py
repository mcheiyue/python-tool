import os
import subprocess
from typing import Optional
from .base import ExternalTool

class PandocTool(ExternalTool):
    """Pandoc 文档转换工具"""
    
    name = "pandoc"
    executable_names = ("pandoc.exe", "pandoc")
    supports_portable_uninstall = True
    display_name = "Pandoc"
    description = "专业文档转换工具，支持数学公式和高级排版"
    features = "提供 Markdown 转 PDF 功能（支持数学公式）"
    download_url = "https://pandoc.org/installing.html"
    is_required = False  # Markdown 转 PDF 的可选依赖

    def _get_version_from_exe(self, path: str) -> Optional[str]:
        """从 exe 获取版本号"""
        try:
            startupinfo = None
            if os.name == 'nt':
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                
            cmd_result = subprocess.run(
                [path, "--version"], 
                capture_output=True, 
                text=True,
                startupinfo=startupinfo,
                encoding='utf-8'
            )
            if cmd_result.returncode == 0:
                # 输出格式: pandoc 3.1.2 ...
                return cmd_result.stdout.split('\n')[0].split(' ')[1]
        except Exception as e:
            print(f"Error checking Pandoc version: {e}")
        return None
