from typing import Optional, List
from PyQt6.QtCore import QObject, pyqtSignal
from core.external_tools.manager import ExternalToolManager
from core.utils.libreoffice_batch import run_libreoffice_batch


class LibreOfficeEngine(QObject):
    """LibreOffice 转 PDF 引擎 (基于 CLI)"""

    progress = pyqtSignal(int, int, str)
    finished = pyqtSignal(int, int)
    log = pyqtSignal(str)

    def __init__(self, tool_manager=None):
        super().__init__()
        self._is_running = False
        self._tool_manager = tool_manager if tool_manager is not None else ExternalToolManager()

    def is_available(self) -> bool:
        """检查 LibreOffice 是否可用"""
        tool = self._tool_manager.get_tool("libreoffice")
        return tool and tool.is_available()

    def get_executable_path(self) -> Optional[str]:
        """获取 LibreOffice 可执行文件路径"""
        tool = self._tool_manager.get_tool("libreoffice")
        if tool and tool.is_available():
            return tool.get_executable_path()
        return None

    def convert(self, file_paths: List[str], output_format: str = "pdf"):
        """
        使用 LibreOffice 转换文档

        Args:
            file_paths: 要转换的文件路径列表
            output_format: 输出格式 (默认 'pdf')
        """
        self._is_running = True
        total = len(file_paths)

        soffice_path = self.get_executable_path()
        if not soffice_path:
            self.log.emit("❌ LibreOffice 未安装或不可用")
            self.finished.emit(0, total)
            self._is_running = False
            return 0, total

        self.log.emit(f"使用 LibreOffice: {soffice_path}")

        success, fail = run_libreoffice_batch(
            file_paths,
            soffice_path,
            output_format,
            on_progress=self.progress.emit,
            on_log=self.log.emit,
            should_stop=lambda: not self._is_running,
            stop_message="任务停止",
        )

        self.log.emit(f"\n转换完成！成功: {success}, 失败: {fail}")
        self.finished.emit(success, fail)
        self._is_running = False
        return success, fail

    def stop(self):
        """停止当前任务"""
        self._is_running = False
