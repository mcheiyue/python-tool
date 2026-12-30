import os
import markdown
import html2text
from typing import Optional

from core.batch import run as batch_run
from core.external_tools.manager import ExternalToolManager
from core.features.text.html_document import (
    DEFAULT_HTML_LANG,
    build_html_document,
    build_markdown_css,
    normalize_html_lang,
)
from core.features.text.html_sanitizer import (
    sanitize_markdown_html,
    sanitize_pandoc_html_document,
)
from core.utils.pandoc_batch import (
    PandocCancelToken,
    PandocCancelledError,
    allocate_output_paths,
    run_pandoc_batch,
    run_pandoc_process,
)
from core.utils.subprocess_paths import normalize_subprocess_path


class MarkdownConverter:
    """
    Markdown ↔ HTML 转换器
    支持使用基础库 (markdown, html2text) 和 Pandoc (增强功能)
    """

    def __init__(self):
        self._is_running = True
        self._cancel_token: Optional[PandocCancelToken] = None
        self.pandoc_tool = ExternalToolManager().get_tool("pandoc")

    def stop(self):
        self._is_running = False
        token = self._cancel_token
        if token is not None:
            token.cancel()

    def is_pandoc_available(self) -> bool:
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
        convert_single,
        *,
        on_log=None,
        on_progress=None,
        on_finished=None,
    ):
        def log(msg):
            if on_log:
                on_log(msg)

        self._is_running = True
        log(f"开始 {task_label} 转换任务，共 {len(files)} 个文件")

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
                log(msg)

            if not convert_single(file_path, out_path, item_log):
                raise RuntimeError(last_msg or f"转换失败: {file_name}")
            log(f"✅ 成功: {file_name} -> {os.path.basename(out_path)}")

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

    def _run_pandoc_batch(
        self,
        files: list[str],
        output_dir: Optional[str],
        output_ext: str,
        task_label: str,
        convert_single,
        *,
        on_log=None,
        on_progress=None,
        on_finished=None,
        max_workers: Optional[int] = None,
    ):
        pandoc_path = self.pandoc_tool.get_path() if self.pandoc_tool is not None else None
        if not pandoc_path:
            if on_log:
                on_log("错误: 无法获取 Pandoc 路径")
            if on_finished:
                on_finished(0, len(files))
            return

        cancel_token = PandocCancelToken()
        self._cancel_token = cancel_token
        self._is_running = True
        if on_log:
            on_log(f"开始 {task_label} 转换任务，共 {len(files)} 个文件")

        out_paths = allocate_output_paths(files, output_dir, output_ext)
        tasks = list(zip(files, out_paths))

        def worker(task, item_log_cb, token: PandocCancelToken):
            file_path, out_path = task
            file_name = os.path.basename(file_path)

            last_msg = None

            def item_log(msg: str):
                nonlocal last_msg
                last_msg = msg
                item_log_cb(msg)

            ok = convert_single(file_path, out_path, item_log, pandoc_path, token)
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

    def convert_markdown_to_html(
        self,
        files: list[str],
        output_dir: Optional[str] = None,
        use_pandoc: bool = False,
        include_css: bool = True,
        lang: str = DEFAULT_HTML_LANG,
        *,
        on_log=None,
        on_progress=None,
        on_finished=None,
        max_workers: Optional[int] = None,
    ):
        if use_pandoc and self.is_pandoc_available():
            self._run_pandoc_batch(
                files,
                output_dir,
                ".html",
                "Markdown -> HTML",
                lambda file_path, out_path, log, pandoc_path, token: self._md_to_html_pandoc(
                    file_path,
                    out_path,
                    log,
                    lang=lang,
                    include_css=include_css,
                    pandoc_path=pandoc_path,
                    cancel_token=token,
                ),
                on_log=on_log,
                on_progress=on_progress,
                on_finished=on_finished,
                max_workers=max_workers,
            )
            return

        self._run_batch(
            files,
            output_dir,
            ".html",
            "Markdown -> HTML",
            lambda file_path, out_path, log: self._md_to_html_basic(
                file_path, out_path, include_css, log, lang=lang
            ),
            on_log=on_log,
            on_progress=on_progress,
            on_finished=on_finished,
        )

    def convert_html_to_markdown(
        self,
        files: list[str],
        output_dir: Optional[str] = None,
        use_pandoc: bool = False,
        *,
        on_log=None,
        on_progress=None,
        on_finished=None,
        max_workers: Optional[int] = None,
    ):
        if use_pandoc and self.is_pandoc_available():
            self._run_pandoc_batch(
                files,
                output_dir,
                ".md",
                "HTML -> Markdown",
                lambda file_path, out_path, log, pandoc_path, token: self._html_to_md_pandoc(
                    file_path,
                    out_path,
                    log,
                    pandoc_path=pandoc_path,
                    cancel_token=token,
                ),
                on_log=on_log,
                on_progress=on_progress,
                on_finished=on_finished,
                max_workers=max_workers,
            )
            return

        self._run_batch(
            files,
            output_dir,
            ".md",
            "HTML -> Markdown",
            lambda file_path, out_path, log: self._html_to_md_basic(file_path, out_path, log),
            on_log=on_log,
            on_progress=on_progress,
            on_finished=on_finished,
        )

    def _md_to_html_basic(
        self,
        input_path: str,
        output_path: str,
        include_css: bool,
        log,
        lang: str = DEFAULT_HTML_LANG,
    ) -> bool:
        try:
            with open(input_path, 'r', encoding='utf-8') as f:
                text = f.read()

            # 扩展配置
            extensions = [
                'markdown.extensions.extra',
                'markdown.extensions.codehilite',
                'markdown.extensions.toc',
                'markdown.extensions.tables',
                'markdown.extensions.fenced_code'
            ]

            html_body = sanitize_markdown_html(
                markdown.markdown(text, extensions=extensions)
            )

            css = build_markdown_css(dark=False, standalone=True) if include_css else ""
            full_html = build_html_document(
                html_body,
                title=os.path.basename(input_path),
                lang=lang,
                css=css,
                standalone=True,
            )

            with open(output_path, 'w', encoding='utf-8') as f:
                f.write(full_html)

            return True
        except Exception as e:
            log(f"Basic MD->HTML Error: {e}")
            return False

    def _html_to_md_basic(self, input_path: str, output_path: str, log) -> bool:
        try:
            with open(input_path, 'r', encoding='utf-8') as f:
                html_content = f.read()
                
            h = html2text.HTML2Text()
            h.ignore_links = False
            h.body_width = 0 # 不自动换行
            h.ignore_images = False
            h.ignore_emphasis = False
            
            md_content = h.handle(html_content)
            
            with open(output_path, 'w', encoding='utf-8') as f:
                f.write(md_content)
                
            return True
        except Exception as e:
            log(f"Basic HTML->MD Error: {e}")
            return False

    def _md_to_html_pandoc(
        self,
        input_path: str,
        output_path: str,
        log,
        lang: str = DEFAULT_HTML_LANG,
        include_css: bool = True,
        *,
        pandoc_path: Optional[str] = None,
        cancel_token: Optional[PandocCancelToken] = None,
    ) -> bool:
        safe_input_path = normalize_subprocess_path(input_path)
        safe_output_path = normalize_subprocess_path(output_path)
        resolved_lang = normalize_html_lang(lang)
        # 基础命令: pandoc -o output.html --standalone --metadata title="Title" --metadata lang=zh-CN -- input.md
        args = [
            "-o", safe_output_path,
            "--standalone",  # 生成完整 HTML
            "--metadata", f"title={os.path.basename(safe_input_path)}",
            "--metadata", f"lang={resolved_lang}",
            "--",
            safe_input_path,
        ]

        if not self._exec_pandoc(
            args,
            on_log=log,
            pandoc_path=pandoc_path,
            cancel_token=cancel_token,
        ):
            return False

        try:
            with open(safe_output_path, 'r', encoding='utf-8') as f:
                raw_html = f.read()
            css = build_markdown_css(dark=False, standalone=True) if include_css else ""
            sanitized_html = sanitize_pandoc_html_document(
                raw_html,
                css=css,
                default_lang=resolved_lang,
            )
            with open(safe_output_path, 'w', encoding='utf-8') as f:
                f.write(sanitized_html)
            return True
        except Exception as e:
            log(f"Pandoc Execution Error: {e}")
            return False

    def _html_to_md_pandoc(
        self,
        input_path: str,
        output_path: str,
        log,
        *,
        pandoc_path: Optional[str] = None,
        cancel_token: Optional[PandocCancelToken] = None,
    ) -> bool:
        safe_input_path = normalize_subprocess_path(input_path)
        safe_output_path = normalize_subprocess_path(output_path)
        # 基础命令: pandoc -f html -t gfm -o output.md --wrap=none -- input.html
        # 可以添加 -f html -t markdown_strict 或 gfm
        args = [
            "-f", "html",
            "-t", "gfm",  # GitHub Flavored Markdown
            "-o", safe_output_path,
            "--wrap=none",  # 不自动换行
            "--",
            safe_input_path,
        ]
        return self._exec_pandoc(
            args,
            on_log=log,
            pandoc_path=pandoc_path,
            cancel_token=cancel_token,
        )