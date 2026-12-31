import subprocess
import os
import tempfile
import shutil
import threading
from dataclasses import dataclass
from typing import Dict, Any, Optional, Callable, List
from PyQt6.QtCore import pyqtSignal
from core import task_registry
from core.task_registry import ManagedThread
from core.utils.pandoc_batch import (
    PandocCancelToken,
    PandocCancelledError,
    _ORIG_SUBPROCESS_RUN,
    _terminate_process,
)
from .base import PluginBase

_PDF_ENGINE_CANDIDATES = ("xelatex", "pdflatex", "wkhtmltopdf")
_UNSET = object()


@dataclass(frozen=True)
class PandocPdfResolution:
    """单次探测解析得到的 Pandoc PDF 运行时元数据。"""

    available: bool
    pandoc_exe: Optional[str] = None
    pdf_engine: Optional[str] = None

    @property
    def ready(self) -> bool:
        return self.available and self.pdf_engine is not None


def _probe_pdf_engine_in_path() -> Optional[str]:
    """按优先级扫描 PATH 中的 PDF 引擎，返回首个命中的引擎名称。"""
    for engine in _PDF_ENGINE_CANDIDATES:
        if shutil.which(engine):
            return engine
    return None


class _PdfEngineResolver(ManagedThread):
    """常驻 PDF 引擎后台探测线程：在工作线程扫描 PATH，在主线程扇出回调。"""

    resolved = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self._waiters: List[Callable[[Optional[str]], None]] = []
        self._waiters_lock = threading.Lock()
        self.finished.connect(self._restart_pending)

    def _restart_pending(self):
        with self._waiters_lock:
            if task_registry.registry.closing:
                self._waiters.clear()
                return
            pending = bool(self._waiters)
        if pending and not self.isRunning():
            self.start()

    def add_callback(self, callback: Callable[[Optional[str]], None]):
        with self._waiters_lock:
            self._waiters.append(callback)

    def run(self):
        try:
            if self.isInterruptionRequested():
                return
            engine = _probe_pdf_engine_in_path()
        except Exception:
            engine = None
        if not self.isInterruptionRequested():
            self.resolved.emit(engine)

    def _fan_out(self, engine: Optional[str]):
        with self._waiters_lock:
            waiters, self._waiters = self._waiters, []
        if task_registry.registry.closing:
            return
        for callback in waiters:
            try:
                callback(engine)
            except Exception:
                pass


class PandocPlugin(PluginBase):
    name = "pandoc"
    display_name = "Pandoc 转换引擎"
    description = "专业文档转换工具，支持数学公式和高级排版 (需安装 Pandoc)"
    version = "1.0.0"
    
    requires_external = True
    external_tool = "pandoc"
    download_url = "https://pandoc.org/installing.html"
    
    capabilities = ["markdown_to_pdf", "markdown_to_docx", "html_to_docx"]
    priority = 10  # 高优先级

    def __init__(self):
        super().__init__()
        self._pdf_engine_lock = threading.RLock()
        self._pdf_engine_checked: bool = False
        self._cached_pdf_engine: Optional[str] = None
        self._pdf_engine_resolver: Optional[_PdfEngineResolver] = None

    def detect_pdf_engine(self, *, force_refresh: bool = False) -> Optional[str]:
        """探测可用的 PDF 引擎并缓存结果；force_refresh=True 时重新扫描 PATH。"""
        with self._pdf_engine_lock:
            if self._pdf_engine_checked and not force_refresh:
                return self._cached_pdf_engine

        engine = _probe_pdf_engine_in_path()
        with self._pdf_engine_lock:
            self._cached_pdf_engine = engine
            self._pdf_engine_checked = True
        return engine

    def invalidate_pdf_engine_cache(self) -> None:
        """使已缓存的 PDF 引擎探测结果失效。"""
        with self._pdf_engine_lock:
            self._pdf_engine_checked = False
            self._cached_pdf_engine = None

    def invalidate_availability_cache(self) -> None:
        """同时使插件可用性快照与 PDF 引擎缓存失效。"""
        super().invalidate_availability_cache()
        self.invalidate_pdf_engine_cache()

    def get_cached_pdf_engine(self) -> Optional[str]:
        """非阻塞读取已缓存的 PDF 引擎名称；未探测或无可用引擎时返回 None。"""
        with self._pdf_engine_lock:
            if not self._pdf_engine_checked:
                return None
            return self._cached_pdf_engine

    @property
    def cached_has_pdf_engine(self) -> Optional[bool]:
        """非阻塞读取已缓存的 PDF 引擎可用性；尚未探测时返回 None。"""
        available = self.is_available_cached()
        if available is False:
            return False
        with self._pdf_engine_lock:
            if available is True and self._pdf_engine_checked:
                return self._cached_pdf_engine is not None
        return None

    def _refresh_pdf_engine_async(
        self,
        callback: Callable[[Optional[str]], None],
    ) -> Optional[_PdfEngineResolver]:
        """在后台线程重新探测 PDF 引擎并更新缓存，完成后在主线程回调。"""
        if task_registry.registry.closing:
            return None
        with self._pdf_engine_lock:
            resolver = self._pdf_engine_resolver
            if resolver is None:
                resolver = _PdfEngineResolver()
                resolver.resolved.connect(resolver._fan_out)
                self._pdf_engine_resolver = resolver

        def _on_engine(engine: Optional[str]):
            with self._pdf_engine_lock:
                self._cached_pdf_engine = engine
                self._pdf_engine_checked = True
            callback(engine)

        resolver.add_callback(_on_engine)
        if not resolver.isRunning():
            resolver.start()
        return resolver

    def refresh_availability_async(
        self,
        callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        """异步刷新 Pandoc 状态，并在可用时同步刷新 PDF 引擎缓存（全程不阻塞主线程）。"""
        def _after_pandoc(result: Dict[str, Any]):
            if not result.get("available"):
                with self._pdf_engine_lock:
                    self._cached_pdf_engine = None
                    self._pdf_engine_checked = True
                snapshot = dict(result)
                snapshot["has_pdf_engine"] = False
                snapshot["pdf_engine"] = None
                snapshot = self._store_availability_snapshot(snapshot)
                if callback is not None:
                    callback(snapshot)
                return

            def _after_pdf_engine(engine: Optional[str]):
                snapshot = dict(result)
                snapshot["has_pdf_engine"] = engine is not None
                snapshot["pdf_engine"] = engine
                snapshot = self._store_availability_snapshot(snapshot)
                if callback is not None:
                    callback(snapshot)

            self._refresh_pdf_engine_async(_after_pdf_engine)

        return super().refresh_availability_async(_after_pandoc)

    @property
    def has_pdf_engine(self) -> bool:
        """检查是否有可用的 PDF 引擎 (如 xelatex)，复用缓存直到显式刷新或失效。"""
        if not self.is_available:
            return False
        return self.detect_pdf_engine() is not None

    def resolve_pdf_runtime(
        self,
        *,
        skip_availability_check: bool = False,
        force_refresh_engine: bool = False,
    ) -> PandocPdfResolution:
        """单次探测并解析 Pandoc 可用性、可执行路径与首个可用 PDF 引擎（xelatex > pdflatex > wkhtmltopdf）。"""
        if not skip_availability_check and not self.is_available:
            return PandocPdfResolution(available=False)

        cached = self.get_cached_availability() or {}
        pandoc_exe = cached.get("path") or self.get_executable_path() or "pandoc"
        pdf_engine = self.detect_pdf_engine(force_refresh=force_refresh_engine)
        return PandocPdfResolution(
            available=True,
            pandoc_exe=pandoc_exe,
            pdf_engine=pdf_engine,
        )

    def convert(
        self,
        content: str,
        input_format: str = "markdown",
        output_format: str = "pdf",
        output_path: str = None,
        extra_args: list = None,
        *,
        pandoc_exe: Optional[str] = None,
        pdf_engine: Any = _UNSET,
        skip_availability_check: bool = False,
        cancel_token: Optional[PandocCancelToken] = None,
    ):
        """
        使用 Pandoc 转换文档
        :param content: 输入内容字符串
        :param input_format: 输入格式 (默认 markdown)
        :param output_format: 输出格式 (默认 pdf)
        :param output_path: 输出文件路径
        :param extra_args: 额外参数列表
        :param pandoc_exe: 可选的预解析 Pandoc 可执行路径（跳过逐文件 get_executable_path）
        :param pdf_engine: 可选的预解析 PDF 引擎名称（跳过逐文件 detect_pdf_engine）
        :param skip_availability_check: 为 True 时跳过逐文件 is_available 检查
        :param cancel_token: 可选的协作取消令牌，用于批量执行时终止活动子进程
        """
        if cancel_token is not None and cancel_token.is_cancelled():
            raise PandocCancelledError()

        if not skip_availability_check and not self.is_available:
            raise RuntimeError("Pandoc 不可用")

        resolved_exe = pandoc_exe or self.get_executable_path() or "pandoc"
        cmd = [resolved_exe, "-f", input_format, "-t", output_format]

        if output_format == "pdf":
            # 智能选择 PDF 引擎（批量调用方传入预解析值时跳过探测）
            engine = self.detect_pdf_engine() if pdf_engine is _UNSET else pdf_engine
            if engine == "xelatex":
                cmd.extend(["--pdf-engine=xelatex"])
                cmd.extend(["-V", "CJKmainfont=Microsoft YaHei"])
            elif engine == "pdflatex":
                # pdflatex 对中文支持较差，但聊胜于无
                pass
            elif engine == "wkhtmltopdf":
                cmd.extend(["--pdf-engine=wkhtmltopdf"])
            else:
                # 如果没有引擎，Pandoc 可能会报错，或者尝试默认。
                # 最好在调用前检查 has_pdf_engine
                pass

        if extra_args:
            cmd.extend(extra_args)

        if output_path:
            cmd.extend(["-o", output_path])

        # 准备输入
        startupinfo = None
        if os.name == 'nt':
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        if cancel_token is not None and subprocess.run is _ORIG_SUBPROCESS_RUN:
            popen_kwargs: Dict[str, Any] = {
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "encoding": "utf-8",
                "shell": False,
            }
            if startupinfo is not None:
                popen_kwargs["startupinfo"] = startupinfo
            if os.name == 'nt':
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if creationflags:
                    popen_kwargs["creationflags"] = creationflags

            proc = subprocess.Popen(cmd, **popen_kwargs)
            if not cancel_token.register(proc):
                _terminate_process(proc)
                raise PandocCancelledError()

            try:
                _, stderr_text = proc.communicate(input=content)
            except Exception:
                if cancel_token.is_cancelled():
                    _terminate_process(proc)
                    raise PandocCancelledError()
                raise
            finally:
                cancel_token.unregister(proc)

            if cancel_token.is_cancelled():
                raise PandocCancelledError()
            if proc.returncode != 0:
                detail = f" ({stderr_text.strip()})" if stderr_text and stderr_text.strip() else ""
                raise RuntimeError(
                    f"Pandoc 转换失败: Command {cmd!r} returned non-zero exit status {proc.returncode}{detail}"
                )
            return True

        try:
            subprocess.run(
                cmd,
                input=content,
                text=True,
                check=True,
                startupinfo=startupinfo,
                encoding='utf-8'
            )
            if cancel_token is not None and cancel_token.is_cancelled():
                raise PandocCancelledError()
            return True
        except subprocess.CalledProcessError as e:
            if cancel_token is not None and cancel_token.is_cancelled():
                raise PandocCancelledError()
            raise RuntimeError(f"Pandoc 转换失败: {e}")

    def convert_to_docx(self, content: str, output_path: str, reference_docx: str = None, filters: list = None, input_format: str = "markdown"):
        """
        转换为 DOCX 文件
        """
        extra_args = []
        if reference_docx:
            extra_args.extend(["--reference-doc", reference_docx])
            
        if filters:
            for f in filters:
                extra_args.extend(["--lua-filter", f] if f.endswith(".lua") else ["--filter", f])
                
        return self.convert(content, input_format=input_format, output_format="docx", output_path=output_path, extra_args=extra_args)

    def convert_to_docx_bytes(self, content: str, reference_docx: str = None, filters: list = None, input_format: str = "markdown") -> bytes:
        """
        转换为 DOCX 并返回字节流
        使用临时文件方式，因为 Pandoc 对于 DOCX 格式不支持直接输出到 stdout
        """
        if not self.is_available:
            raise RuntimeError("Pandoc 不可用")
            
        pandoc_exe = self.get_executable_path() or "pandoc"
        
        # 创建临时文件用于输出
        with tempfile.NamedTemporaryFile(suffix='.docx', delete=False) as tmp_out:
            tmp_output_path = tmp_out.name
        
        # 创建临时文件用于输入（避免长内容通过 stdin 传递的问题）
        with tempfile.NamedTemporaryFile(suffix='.md', delete=False, mode='w', encoding='utf-8') as tmp_in:
            tmp_in.write(content)
            tmp_input_path = tmp_in.name
        
        try:
            cmd = [pandoc_exe, tmp_input_path, "-f", input_format, "-t", "docx", "-o", tmp_output_path]
            
            if reference_docx:
                cmd.extend(["--reference-doc", reference_docx])
                
            if filters:
                for f in filters:
                    cmd.extend(["--lua-filter", f] if f.endswith(".lua") else ["--filter", f])

            startupinfo = None
            if os.name == 'nt':
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

            subprocess.run(
                cmd,
                capture_output=True,
                check=True,
                startupinfo=startupinfo
            )
            
            # 读取临时文件内容
            with open(tmp_output_path, 'rb') as f:
                return f.read()
                
        except subprocess.CalledProcessError as e:
            # 提供更详细的错误信息，包括标准错误输出
            stderr = e.stderr.decode('utf-8', errors='ignore') if e.stderr else ''
            raise RuntimeError(f"Pandoc 转换失败:\nCommand: {' '.join(cmd)}\nReturn code: {e.returncode}\nStderr: {stderr}")
        finally:
            # 清理临时文件
            for tmp_path in [tmp_input_path, tmp_output_path]:
                try:
                    if os.path.exists(tmp_path):
                        os.unlink(tmp_path)
                except Exception:
                    pass

    def convert_html_to_docx(self, html_content: str, output_path: str, reference_docx: str = None, filters: list = None):
        """
        HTML 转换为 DOCX
        """
        return self.convert_to_docx(html_content, output_path, reference_docx, filters, input_format="html")
    
    def convert_html_to_docx_bytes(self, html_content: str, reference_docx: str = None, filters: list = None) -> bytes:
        """
        HTML 转换为 DOCX 字节流
        """
        return self.convert_to_docx_bytes(html_content, reference_docx, filters, input_format="html")
