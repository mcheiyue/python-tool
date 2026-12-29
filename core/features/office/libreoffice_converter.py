"""LibreOffice 通用格式转换器

支持的格式转换：
- 文档: ODT ↔ DOCX, DOC → DOCX, PDF → DOCX
- 表格: ODS ↔ XLSX, XLS → XLSX
- 演示: ODP ↔ PPTX, PPT → PPTX
- 通用: 各种格式 → PDF
"""

import os
from typing import Dict, List, Optional

from core.batch import run as batch_run
from core.external_tools.manager import ExternalToolManager
from core.utils.libreoffice_batch import (
    convert_single_file_with_libreoffice,
    run_libreoffice_batch,
)
from core.utils.logger import AppLogger, timed_operation
from core.utils.subprocess_paths import (
    normalize_optional_subprocess_path,
    normalize_subprocess_path,
)


class LibreOfficeFormatConverter:
    """LibreOffice 通用格式转换器"""
    
    # 支持的格式映射 (输入格式 -> 可选输出格式)
    SUPPORTED_FORMATS = {
        # 文档格式
        'odt': ['docx', 'pdf', 'doc', 'html', 'txt'],
        'docx': ['odt', 'pdf', 'html', 'txt'],
        'doc': ['docx', 'odt', 'pdf', 'html', 'txt'],
        
        # 表格格式
        'ods': ['xlsx', 'pdf', 'xls', 'csv', 'html'],
        'xlsx': ['ods', 'pdf', 'csv', 'html'],
        'xls': ['xlsx', 'ods', 'pdf', 'csv', 'html'],
        
        # 演示格式
        'odp': ['pptx', 'pdf', 'ppt', 'html'],
        'pptx': ['odp', 'pdf', 'html'],
        'ppt': ['pptx', 'odp', 'pdf', 'html'],
        
        # 其他支持的输入格式
        'rtf': ['docx', 'odt', 'pdf', 'txt'],
        'txt': ['pdf', 'docx', 'odt'],
        'html': ['pdf', 'docx', 'odt'],
    }

    def __init__(self):
        self._is_running = False
        self._tool_manager = ExternalToolManager()
        self._logger = AppLogger()
        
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
    
    def get_supported_output_formats(self, input_ext: str) -> List[str]:
        """获取输入格式支持的输出格式列表
        
        Args:
            input_ext: 输入文件扩展名（不含点号，如 'odt'）
            
        Returns:
            支持的输出格式列表
        """
        return self.SUPPORTED_FORMATS.get(input_ext.lower(), [])
    
    def is_format_supported(self, input_ext: str, output_ext: str) -> bool:
        """检查格式转换是否支持
        
        Args:
            input_ext: 输入格式扩展名
            output_ext: 输出格式扩展名
            
        Returns:
            是否支持该转换
        """
        supported = self.get_supported_output_formats(input_ext)
        return output_ext.lower() in supported
    
    @timed_operation("LibreOffice 批量格式转换")
    def convert_batch(self, file_paths: List[str], output_format: str, 
                     output_dir: Optional[str] = None, *,
                     on_log=None, on_progress=None, on_finished=None):
        """批量转换文件格式
        
        Args:
            file_paths: 要转换的文件路径列表
            output_format: 目标格式（如 'pdf', 'docx', 'odt'）
            output_dir: 输出目录（None = 与源文件同目录）
        """

        def log(msg):
            if on_log:
                on_log(msg)

        self._is_running = True
        total = len(file_paths)

        soffice_path = self.get_executable_path()
        if not soffice_path:
            log("❌ LibreOffice 未安装或不可用")
            self._logger.error("LibreOffice 不可用")
            if on_finished:
                on_finished(0, total)
            self._is_running = False
            return

        log(f"📦 使用 LibreOffice: {soffice_path}")
        log(f"🎯 目标格式: {output_format.upper()}")
        self._logger.info(f"开始批量转换 {total} 个文件到 {output_format}")

        def _validate_format(input_ext: str, target_fmt: str) -> Optional[str]:
            if not self.is_format_supported(input_ext, target_fmt):
                return f"不支持 {input_ext.upper()} → {target_fmt.upper()} 转换"
            return None

        def _on_item_result(
            input_path: str,
            ok: bool,
            output_path: Optional[str],
            error_msg: Optional[str],
        ) -> None:
            if ok:
                self._logger.info(f"转换成功: {input_path} -> {output_path or 'N/A'}")
            elif error_msg and error_msg.startswith("不支持 "):
                self._logger.warning(f"{error_msg}: {input_path}")
            else:
                self._logger.error(f"转换失败: {input_path} - {error_msg or '未知错误'}")

        resolved_output_dir = normalize_optional_subprocess_path(output_dir)
        grouped: Dict[str, List[str]] = {}
        for path in file_paths:
            target_dir = (
                resolved_output_dir
                if resolved_output_dir
                else os.path.dirname(normalize_subprocess_path(path))
            )
            group_key = os.path.normcase(os.path.normpath(target_dir))
            grouped.setdefault(group_key, []).append(path)

        success = 0
        fail = 0
        completed = 0

        def _forward_progress(_cur: int, _group_total: int, file_name: str) -> None:
            nonlocal completed
            completed += 1
            if on_progress:
                on_progress(completed, total, file_name)

        def _process_group(group_paths: List[str]) -> None:
            nonlocal success, fail
            group_ok, group_fail = run_libreoffice_batch(
                group_paths,
                soffice_path,
                output_format,
                output_dir,
                format_validator=_validate_format,
                on_log=on_log,
                on_progress=_forward_progress,
                on_item_result=_on_item_result,
                should_stop=lambda: not self._is_running,
                stop_message="⏹️ 任务已停止",
            )
            success += group_ok
            fail += group_fail

        try:
            batch_run(
                grouped.values(),
                _process_group,
                on_log=on_log,
                should_stop=lambda: not self._is_running,
            )
        finally:
            if not self._is_running:
                self._logger.info("用户停止任务")
            self._is_running = False

        # 完成统计
        log("")
        log(f"✨ 转换完成！成功: {success}, 失败: {fail}")
        self._logger.info(f"批量转换完成 - 成功: {success}, 失败: {fail}")
        if on_finished:
            on_finished(success, fail)

    def _convert_single_file(self, input_path: str, output_format: str,
                            output_dir: Optional[str], soffice_path: str) -> dict:
        """转换单个文件

        Returns:
            {'success': bool, 'error': str, 'output_path': str}
        """
        return convert_single_file_with_libreoffice(
            input_path,
            output_format,
            output_dir,
            soffice_path,
        )
    
    def stop(self):
        """停止当前任务"""
        self._is_running = False
        self._logger.info("用户请求停止转换任务")