import os
import markdown
import html2text
from typing import Optional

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
        on_finished=None
    ):
        def log(msg):
            if on_log:
                on_log(msg)

        def progress(curr, total, message):
            if on_progress:
                on_progress(curr, total, message)

        def finished(ok, fail):
            if on_finished:
                on_finished(ok, fail)

        self._is_running = True
        success_count = 0
        fail_count = 0
        total = len(files)

        log(f"开始 Markdown -> HTML 转换任务，共 {total} 个文件")

        for i, file_path in enumerate(files):
            if not self._is_running:
                break

            file_name = os.path.basename(file_path)
            progress(i, total, f"正在处理: {file_name}")

            try:
                if output_dir:
                    out_path = os.path.join(output_dir, os.path.splitext(file_name)[0] + ".html")
                else:
                    out_path = os.path.splitext(file_path)[0] + ".html"

                if use_pandoc and self.is_pandoc_available():
                    result = self._md_to_html_pandoc(
                        file_path,
                        out_path,
                        log,
                        lang=lang,
                        include_css=include_css,
                    )
                else:
                    result = self._md_to_html_basic(file_path, out_path, include_css, log, lang=lang)

                if result:
                    success_count += 1
                    log(f"✅ 成功: {file_name} -> {os.path.basename(out_path)}")
                else:
                    fail_count += 1

            except Exception as e:
                fail_count += 1
                log(f"❌ 失败 {file_name}: {str(e)}")

        progress(total, total, "完成")
        finished(success_count, fail_count)
        self._is_running = False

    def convert_html_to_markdown(
        self,
        files: list[str],
        output_dir: Optional[str] = None,
        use_pandoc: bool = False,
        *,
        on_log=None,
        on_progress=None,
        on_finished=None
    ):
        def log(msg):
            if on_log:
                on_log(msg)

        def progress(curr, total, message):
            if on_progress:
                on_progress(curr, total, message)

        def finished(ok, fail):
            if on_finished:
                on_finished(ok, fail)

        self._is_running = True
        success_count = 0
        fail_count = 0
        total = len(files)

        log(f"开始 HTML -> Markdown 转换任务，共 {total} 个文件")

        for i, file_path in enumerate(files):
            if not self._is_running:
                break

            file_name = os.path.basename(file_path)
            progress(i, total, f"正在处理: {file_name}")

            try:
                if output_dir:
                    out_path = os.path.join(output_dir, os.path.splitext(file_name)[0] + ".md")
                else:
                    out_path = os.path.splitext(file_path)[0] + ".md"

                if use_pandoc and self.is_pandoc_available():
                    result = self._html_to_md_pandoc(file_path, out_path, log)
                else:
                    result = self._html_to_md_basic(file_path, out_path, log)

                if result:
                    success_count += 1
                    log(f"✅ 成功: {file_name} -> {os.path.basename(out_path)}")
                else:
                    fail_count += 1

            except Exception as e:
                fail_count += 1
                log(f"❌ 失败 {file_name}: {str(e)}")

        progress(total, total, "完成")
        finished(success_count, fail_count)
        self._is_running = False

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
        pandoc_path = self.pandoc_tool.get_path()
        if not pandoc_path:
            return False

        import subprocess
        safe_input_path = normalize_subprocess_path(input_path)
        safe_output_path = normalize_subprocess_path(output_path)
        resolved_lang = normalize_html_lang(lang)
        # 基础命令: pandoc -o output.html --standalone --metadata title="Title" --metadata lang=zh-CN -- input.md
        cmd = [
            pandoc_path,
            "-o", safe_output_path,
            "--standalone", # 生成完整 HTML
            "--metadata", f"title={os.path.basename(safe_input_path)}",
            "--metadata", f"lang={resolved_lang}",
            "--",
            safe_input_path,
        ]

        try:
            subprocess.run(cmd, check=True, capture_output=True)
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
        except subprocess.CalledProcessError as e:
            log(f"Pandoc Error: {e.stderr.decode('utf-8', errors='ignore')}")
            return False
        except Exception as e:
            log(f"Pandoc Execution Error: {e}")
            return False

    def _html_to_md_pandoc(self, input_path: str, output_path: str, log) -> bool:
        pandoc_path = self.pandoc_tool.get_path()
        if not pandoc_path:
            return False

        import subprocess
        safe_input_path = normalize_subprocess_path(input_path)
        safe_output_path = normalize_subprocess_path(output_path)
        # 基础命令: pandoc -f html -t gfm -o output.md --wrap=none -- input.html
        # 可以添加 -f html -t markdown_strict 或 gfm
        cmd = [
            pandoc_path,
            "-f", "html",
            "-t", "gfm", # GitHub Flavored Markdown
            "-o", safe_output_path,
            "--wrap=none", # 不自动换行
            "--",
            safe_input_path,
        ]

        try:
            subprocess.run(cmd, check=True, capture_output=True)
            return True
        except subprocess.CalledProcessError as e:
            log(f"Pandoc Error: {e.stderr.decode('utf-8', errors='ignore')}")
            return False
        except Exception as e:
            log(f"Pandoc Execution Error: {e}")
            return False