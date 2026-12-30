"""
Pandoc Markdown 转 PDF 模块
支持数学公式、代码高亮、中文字体
"""
import os
import subprocess
import platform
from typing import List, Optional

from core.external_tools.manager import ExternalToolManager
from core.utils.logger import AppLogger, timed_operation
from core.utils.pandoc_batch import (
    PandocCancelToken,
    PandocCancelledError,
    allocate_output_paths,
    run_pandoc_batch,
    run_pandoc_process,
)
from core.utils.subprocess_paths import (
    normalize_optional_subprocess_path,
    normalize_subprocess_path,
)


class PandocMarkdownToPdf:
    """使用 Pandoc 将 Markdown 转换为 PDF"""

    def __init__(self):
        self._is_running = False
        self._cancel_token: Optional[PandocCancelToken] = None
        self.pandoc_tool = ExternalToolManager().get_tool("pandoc")
        self.logger = AppLogger()
    
    def is_available(self) -> bool:
        """检查 Pandoc 是否可用"""
        return self.pandoc_tool.check_installed() and not self.pandoc_tool.is_disabled
    
    def stop(self):
        """停止当前任务"""
        self._is_running = False
        token = self._cancel_token
        if token is not None:
            token.cancel()
    
    @timed_operation("Pandoc Markdown to PDF")
    def convert_batch(
        self,
        files: List[str],
        output_dir: Optional[str] = None,
        enable_math: bool = True,
        enable_highlight: bool = True,
        pdf_engine: str = "xelatex",
        template: Optional[str] = None,
        *,
        on_log=None,
        on_progress=None,
        on_finished=None,
        max_workers: Optional[int] = None,
    ):
        """
        批量将 Markdown 转换为 PDF
        
        Args:
            files: Markdown 文件路径列表
            output_dir: 输出目录（None 则输出到源文件同目录）
            enable_math: 启用数学公式支持（MathJax）
            enable_highlight: 启用代码高亮
            pdf_engine: PDF 引擎（xelatex/pdflatex/lualatex/wkhtmltopdf）
            template: 自定义模板文件路径
            max_workers: 可选并发工作线程数覆盖值
        """

        def log(msg):
            if on_log:
                on_log(msg)

        if not self.is_available():
            log("❌ Pandoc 未安装或已禁用")
            if on_finished:
                on_finished(0, len(files))
            return

        pandoc_path = self.pandoc_tool.get_path()
        if not pandoc_path:
            log("错误: 无法获取 Pandoc 路径")
            if on_finished:
                on_finished(0, len(files))
            return

        if not self._check_pdf_engine(pdf_engine):
            log(f"错误: 找不到 PDF 引擎 '{pdf_engine}'。请安装 TeX Live (包含 xelatex) 或 wkhtmltopdf，或者在设置中选择已安装的引擎。")
            if on_finished:
                on_finished(0, len(files))
            return

        cancel_token = PandocCancelToken()
        self._cancel_token = cancel_token
        self._is_running = True
        total = len(files)

        log(f"开始 Markdown → PDF 转换任务，共 {total} 个文件")
        log(f"PDF 引擎: {pdf_engine}")
        self.logger.info(f"Pandoc MD→PDF: {total} files, engine={pdf_engine}")

        out_paths = allocate_output_paths(files, output_dir, ".pdf")
        tasks = list(zip(files, out_paths))

        def worker(task, item_log_cb, token: PandocCancelToken):
            file_path, out_path = task
            file_name = os.path.basename(file_path)

            last_msg = None

            def item_log(msg: str):
                nonlocal last_msg
                last_msg = msg
                item_log_cb(msg)

            try:
                success = self._convert_single(
                    file_path,
                    out_path,
                    enable_math,
                    enable_highlight,
                    pdf_engine,
                    template,
                    item_log,
                    pandoc_path=pandoc_path,
                    skip_engine_check=True,
                    cancel_token=token,
                )
            except PandocCancelledError:
                raise
            except Exception as e:
                self.logger.error(f"Failed to convert {file_name}: {e}")
                raise

            if token.is_cancelled():
                raise PandocCancelledError()

            if not success:
                raise RuntimeError(last_msg or f"转换失败: {file_name}")

            item_log_cb(f"✅ 成功: {file_name} → {os.path.basename(out_path)}")
            self.logger.info(f"Converted: {file_name}")

        try:
            success_count, fail_count = run_pandoc_batch(
                tasks,
                worker,
                max_workers=max_workers,
                cancel_token=cancel_token,
                should_stop=lambda: not self._is_running,
                on_log=on_log,
                on_progress=on_progress,
                on_finished=on_finished,
                item_label=lambda task: os.path.basename(task[0]),
            )
        finally:
            self._is_running = False
            self._cancel_token = None

        self.logger.info(f"Pandoc MD→PDF completed: {success_count} success, {fail_count} failed")
    
    def _convert_single(
        self,
        input_path: str,
        output_path: str,
        enable_math: bool,
        enable_highlight: bool,
        pdf_engine: str,
        template: Optional[str],
        log,
        *,
        pandoc_path: Optional[str] = None,
        skip_engine_check: bool = False,
        cancel_token: Optional[PandocCancelToken] = None,
    ) -> bool:
        """转换单个文件"""
        resolved_pandoc_path = (
            pandoc_path if pandoc_path is not None else self.pandoc_tool.get_path()
        )
        if not resolved_pandoc_path:
            log("错误: 无法获取 Pandoc 路径")
            return False
            
        # 检查 PDF 引擎是否存在
        if not skip_engine_check and not self._check_pdf_engine(pdf_engine):
            log(f"错误: 找不到 PDF 引擎 '{pdf_engine}'。请安装 TeX Live (包含 xelatex) 或 wkhtmltopdf，或者在设置中选择已安装的引擎。")
            return False
        
        safe_input_path = normalize_subprocess_path(input_path)
        safe_output_path = normalize_subprocess_path(output_path)
        safe_template = normalize_optional_subprocess_path(template)

        # 构建命令（所有选项前置，'--' 后仅放位置输入路径）
        cmd = [
            resolved_pandoc_path,
            "-o", safe_output_path,
            f"--pdf-engine={pdf_engine}",
            "--standalone",  # 生成完整文档
        ]
        
        # 数学公式支持
        if enable_math:
            cmd.extend(["--mathjax"])
        
        # 代码高亮
        if enable_highlight:
            # 使用 --highlight-style=tango
            # 注意: 如果 Pandoc 版本较旧或较新，可能会有警告，但通常这是标准做法
            cmd.extend(["--highlight-style=tango"])
        
        # 中文支持 (XeLaTeX)
        if pdf_engine in ['xelatex', 'lualatex']:
            # 设置中文字体
            if platform.system() == 'Windows':
                cmd.extend([
                    "-V", "mainfont=Microsoft YaHei",
                    "-V", "monofont=Consolas",
                ])
            elif platform.system() == 'Darwin':  # macOS
                cmd.extend([
                    "-V", "mainfont=PingFang SC",
                    "-V", "monofont=Menlo",
                ])
            else:  # Linux
                cmd.extend([
                    "-V", "mainfont=Noto Sans CJK SC",
                    "-V", "monofont=DejaVu Sans Mono",
                ])
            
            # 页边距
            cmd.extend(["-V", "geometry:margin=1in"])
        
        # 自定义模板
        if safe_template and os.path.exists(safe_template):
            cmd.extend(["--template", safe_template])
        
        # 元数据与位置输入文件
        cmd.extend([
            "--metadata", f"title={os.path.splitext(os.path.basename(safe_input_path))[0]}",
            "--",
            safe_input_path,
        ])
        
        result = run_pandoc_process(
            cmd,
            timeout=120,  # 2 分钟超时
            cancel_token=cancel_token,
            hide_window=True,
        )

        if result.cancelled:
            if cancel_token is not None:
                raise PandocCancelledError()
            return False

        if result.timed_out:
            log("错误: 转换超时（超过 2 分钟）")
            self.logger.error("Pandoc conversion timeout")
            return False

        if result.error is not None:
            log(f"执行异常: {result.error}")
            self.logger.error(f"Pandoc execution error: {result.error}")
            return False

        if result.returncode != 0:
            error_msg = result.stderr
            log(f"Pandoc 错误: {error_msg}")
            self.logger.error(f"Pandoc error: {error_msg}")
            return False

        return True

    def _check_pdf_engine(self, engine_name: str) -> bool:
        """检查 PDF 引擎是否在 PATH 中可用"""
        import shutil
        return shutil.which(engine_name) is not None