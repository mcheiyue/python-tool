import os
from typing import Optional

from core.external_tools.manager import ExternalToolManager
from core.utils.pandoc_batch import (
    PandocCancelToken,
    PandocCancelledError,
    allocate_isolated_media_dirs,
    run_pandoc_batch,
    run_pandoc_process,
)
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
        self._cancel_token: Optional[PandocCancelToken] = None
        self.pandoc_tool = ExternalToolManager().get_tool("pandoc")

    def stop(self):
        """停止当前任务"""
        self._is_running = False
        token = self._cancel_token
        if token is not None:
            token.cancel()

    def is_pandoc_available(self) -> bool:
        """检查 Pandoc 是否可用"""
        return self.pandoc_tool.check_installed()

    def _exec_pandoc(
        self,
        args: list[str],
        *,
        on_log=None,
        pandoc_path: Optional[str] = None,
        cancel_token: Optional[PandocCancelToken] = None,
    ) -> bool:
        resolved_path = pandoc_path
        if resolved_path is None:
            if self.pandoc_tool is None:
                return False
            resolved_path = self.pandoc_tool.get_path()
        if not resolved_path:
            return False

        result = run_pandoc_process(
            [resolved_path, *args],
            cancel_token=cancel_token,
            hide_window=True,
            legacy_check_mode=True,
        )
        if result.cancelled:
            if cancel_token is not None:
                raise PandocCancelledError()
            return False
        if result.error is not None:
            if on_log:
                on_log(f"Pandoc Execution Error: {result.error}")
            return False
        if result.returncode != 0:
            if on_log:
                on_log(f"Pandoc Error: {result.stderr}")
            return False
        return True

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
        max_workers: Optional[int] = None,
        isolate_media: bool = False,
    ):
        if not self.is_pandoc_available():
            if on_log:
                on_log(missing_pandoc_msg)
            if on_finished:
                on_finished(0, len(files))
            return

        pandoc_path = self.pandoc_tool.get_path()
        if not pandoc_path:
            if on_log:
                on_log(missing_pandoc_msg)
            if on_finished:
                on_finished(0, len(files))
            return

        cancel_token = PandocCancelToken()
        self._cancel_token = cancel_token
        self._is_running = True
        if on_log:
            on_log(f"开始 {task_label} 转换任务，共 {len(files)} 个文件")

        out_paths = []
        for file_path in files:
            file_name = os.path.basename(file_path)
            if output_dir:
                out_path = os.path.join(output_dir, os.path.splitext(file_name)[0] + output_ext)
            else:
                out_path = os.path.splitext(file_path)[0] + output_ext
            out_paths.append(out_path)

        if isolate_media and len(files) > 1:
            media_dirs: list[Optional[str]] = list(allocate_isolated_media_dirs(out_paths))
        else:
            media_dirs = [None] * len(files)

        tasks = list(zip(files, out_paths, media_dirs))

        def worker(task, item_log_cb, token: PandocCancelToken):
            file_path, out_path, media_dir = task
            file_name = os.path.basename(file_path)
            last_msg = None

            def item_log(msg: str):
                nonlocal last_msg
                last_msg = msg
                item_log_cb(msg)

            ok = convert_single(file_path, out_path, item_log, pandoc_path, media_dir, token)
            if token.is_cancelled():
                raise PandocCancelledError()
            if not ok:
                raise RuntimeError(last_msg or f"转换失败: {file_name}")
            item_log_cb(f"✅ 成功: {file_name} -> {os.path.basename(out_path)}")

        try:
            run_pandoc_batch(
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

    def convert_docx_to_markdown(
        self,
        files: list[str],
        output_dir: Optional[str] = None,
        *,
        on_log=None,
        on_progress=None,
        on_finished=None,
        max_workers: Optional[int] = None,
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
            lambda src, dst, item_log, pandoc_path, media_dir, token: self._docx_to_md_pandoc(
                src,
                dst,
                on_log=item_log,
                pandoc_path=pandoc_path,
                media_dir=media_dir,
                cancel_token=token,
            ),
            on_log=on_log,
            on_progress=on_progress,
            on_finished=on_finished,
            max_workers=max_workers,
            isolate_media=True,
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
        max_workers: Optional[int] = None,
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
            lambda src, dst, item_log, pandoc_path, _media_dir, token: self._md_to_docx_pandoc(
                src,
                dst,
                reference_doc,
                on_log=item_log,
                pandoc_path=pandoc_path,
                cancel_token=token,
            ),
            on_log=on_log,
            on_progress=on_progress,
            on_finished=on_finished,
            max_workers=max_workers,
            isolate_media=False,
        )

    def _docx_to_md_pandoc(
        self,
        input_path: str,
        output_path: str,
        on_log=None,
        *,
        pandoc_path: Optional[str] = None,
        media_dir: Optional[str] = None,
        cancel_token: Optional[PandocCancelToken] = None,
    ) -> bool:
        """使用 Pandoc 转换 DOCX -> MD"""
        safe_input_path = normalize_subprocess_path(input_path)
        safe_output_path = normalize_subprocess_path(output_path)
        # 单文件调用保持默认 <output_dir>/media；多文件批处理由调用方传入隔离媒体目录
        resolved_media_dir = (
            normalize_subprocess_path(media_dir)
            if media_dir is not None
            else normalize_subprocess_path(
                os.path.join(os.path.dirname(safe_output_path), "media")
            )
        )
        # 基础命令: pandoc -f docx -t gfm -o output.md --wrap=none --extract-media=... -- input.docx
        args = [
            "-f", "docx",
            "-t", "gfm",  # GitHub Flavored Markdown
            "-o", safe_output_path,
            "--wrap=none",  # 不自动换行
            f"--extract-media={resolved_media_dir}",
            "--",
            safe_input_path,
        ]
        return self._exec_pandoc(
            args,
            on_log=on_log,
            pandoc_path=pandoc_path,
            cancel_token=cancel_token,
        )

    def _md_to_docx_pandoc(
        self,
        input_path: str,
        output_path: str,
        reference_doc: Optional[str] = None,
        on_log=None,
        *,
        pandoc_path: Optional[str] = None,
        cancel_token: Optional[PandocCancelToken] = None,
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
        return self._exec_pandoc(
            args,
            on_log=on_log,
            pandoc_path=pandoc_path,
            cancel_token=cancel_token,
        )