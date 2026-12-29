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
from core.utils.pandoc_runner import run_pandoc
from core.utils.subprocess_paths import normalize_subprocess_path


class MarkdownConverter:
    """
    Markdown ↔ HTML 转换器
    支持使用基础库 (markdown, html2text) 和 Pandoc (增强功能)
    """

    def __init__(self):
        self._is_running = True
        self.pandoc_tool = ExternalToolManager().get_tool("pandoc")

    def stop(self):
        self._is_running = False

    def is_pandoc_available(self) -> bool:
        return self.pandoc_tool.check_installed()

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
    ):
        def _convert(file_path: str, out_path: str, log) -> bool:
            if use_pandoc and self.is_pandoc_available():
                return self._md_to_html_pandoc(
                    file_path,
                    out_path,
                    log,
                    lang=lang,
                    include_css=include_css,
                )
            return self._md_to_html_basic(file_path, out_path, include_css, log, lang=lang)

        self._run_batch(
            files,
            output_dir,
            ".html",
            "Markdown -> HTML",
            _convert,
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
    ):
        def _convert(file_path: str, out_path: str, log) -> bool:
            if use_pandoc and self.is_pandoc_available():
                return self._html_to_md_pandoc(file_path, out_path, log)
            return self._html_to_md_basic(file_path, out_path, log)

        self._run_batch(
            files,
            output_dir,
            ".md",
            "HTML -> Markdown",
            _convert,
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

        if not run_pandoc(self.pandoc_tool, args, on_log=log):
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

    def _html_to_md_pandoc(self, input_path: str, output_path: str, log) -> bool:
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
        return run_pandoc(self.pandoc_tool, args, on_log=log)