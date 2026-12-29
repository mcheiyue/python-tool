import os
from typing import Optional

from core.batch import run as batch_run
from core.external_tools.manager import ExternalToolManager
from core.utils.pandoc_runner import run_pandoc
from core.utils.subprocess_paths import (
    normalize_optional_subprocess_path,
    normalize_subprocess_path,
)
# 注意: core/engines/office/word.py 可能已经有部分功能，这里主要通过 Pandoc 实现双向转换

try:
    import docx
    DOCX_AVAILABLE = True
except ImportError:
    DOCX_AVAILABLE = False


class WordConverter:
    """
    DOCX ↔ Markdown 转换器
    主要依赖 Pandoc 进行转换，因 python-docx 仅适合简单文本操作
    """

    def __init__(self):
        self._is_running = False
        self.pandoc_tool = ExternalToolManager().get_tool("pandoc")

    def stop(self):
        """停止当前任务"""
        self._is_running = False

    def is_pandoc_available(self) -> bool:
        """检查 Pandoc 是否可用"""
        return self.pandoc_tool.check_installed()

    def _run_batch(
        self,
        files: list[str],
        output_dir: Optional[str],
        output_ext: str,
        task_label: str,
        missing_pandoc_msg: str,
        convert_single,
        *,
        on_log=None,
        on_progress=None,
        on_finished=None,
    ):
        if not self.is_pandoc_available():
            if on_log:
                on_log(missing_pandoc_msg)
            if on_finished:
                on_finished(0, len(files))
            return

        self._is_running = True
        if on_log:
            on_log(f"开始 {task_label} 转换任务，共 {len(files)} 个文件")

        def worker(file_path: str):
            file_name = os.path.basename(file_path)
            if output_dir:
                out_path = os.path.join(output_dir, os.path.splitext(file_name)[0] + output_ext)
            else:
                out_path = os.path.splitext(file_path)[0] + output_ext

            last_msg = None

            def item_log(msg: str):
                nonlocal last_msg
                last_msg = msg
                if on_log:
                    on_log(msg)

            if not convert_single(file_path, out_path, item_log):
                raise RuntimeError(last_msg or f"转换失败: {file_name}")
            if on_log:
                on_log(f"✅ 成功: {file_name} -> {os.path.basename(out_path)}")

        progress_cb = (
            (lambda cur, total, path: on_progress(cur, total, f"正在处理: {os.path.basename(path)}"))
            if on_progress
            else None
        )

        try:
            success_count, fail_count = batch_run(
                files,
                worker,
                on_progress=progress_cb,
                on_log=on_log,
                should_stop=lambda: not self._is_running,
            )
        finally:
            self._is_running = False

        if on_finished:
            on_finished(success_count, fail_count)

    def convert_docx_to_markdown(
        self,
        files: list[str],
        output_dir: Optional[str] = None,
        *,
        on_log=None,
        on_progress=None,
        on_finished=None,
    ):
        """
        批量将 DOCX 转换为 Markdown
        """
        self._run_batch(
            files,
            output_dir,
            ".md",
            "DOCX -> Markdown",
            "错误: 需要安装 Pandoc 才能进行 DOCX 转 Markdown",
            lambda src, dst, item_log: self._docx_to_md_pandoc(src, dst, on_log=item_log),
            on_log=on_log,
            on_progress=on_progress,
            on_finished=on_finished,
        )

    def convert_markdown_to_docx(
        self,
        files: list[str],
        output_dir: Optional[str] = None,
        reference_doc: Optional[str] = None,
        *,
        on_log=None,
        on_progress=None,
        on_finished=None,
    ):
        """
        批量将 Markdown 转换为 DOCX
        """
        self._run_batch(
            files,
            output_dir,
            ".docx",
            "Markdown -> DOCX",
            "错误: 需要安装 Pandoc 才能进行 Markdown 转 DOCX",
            lambda src, dst, item_log: self._md_to_docx_pandoc(
                src, dst, reference_doc, on_log=item_log
            ),
            on_log=on_log,
            on_progress=on_progress,
            on_finished=on_finished,
        )

    def _docx_to_md_pandoc(self, input_path: str, output_path: str, on_log=None) -> bool:
        """使用 Pandoc 转换 DOCX -> MD"""
        safe_input_path = normalize_subprocess_path(input_path)
        safe_output_path = normalize_subprocess_path(output_path)
        # 优化：提取图片到 output_path 同级目录的 media 文件夹
        media_dir = normalize_subprocess_path(
            os.path.join(os.path.dirname(safe_output_path), "media")
        )
        # 基础命令: pandoc -f docx -t gfm -o output.md --wrap=none --extract-media=... -- input.docx
        args = [
            "-f", "docx",
            "-t", "gfm",  # GitHub Flavored Markdown
            "-o", safe_output_path,
            "--wrap=none",  # 不自动换行
            f"--extract-media={media_dir}",
            "--",
            safe_input_path,
        ]
        return run_pandoc(self.pandoc_tool, args, on_log=on_log)

    def _md_to_docx_pandoc(
        self,
        input_path: str,
        output_path: str,
        reference_doc: Optional[str] = None,
        on_log=None,
    ) -> bool:
        """使用 Pandoc 转换 MD -> DOCX"""
        safe_input_path = normalize_subprocess_path(input_path)
        safe_output_path = normalize_subprocess_path(output_path)
        safe_reference_doc = normalize_optional_subprocess_path(reference_doc)
        # 基础命令: pandoc -f markdown -o output.docx -- input.md
        args = [
            "-f", "markdown",  # 或 gfm
            "-o", safe_output_path,
        ]

        # 如果有参考文档 (用于样式)
        if safe_reference_doc and os.path.exists(safe_reference_doc):
            args.append(f"--reference-doc={safe_reference_doc}")

        args.extend(["--", safe_input_path])
        return run_pandoc(self.pandoc_tool, args, on_log=on_log)