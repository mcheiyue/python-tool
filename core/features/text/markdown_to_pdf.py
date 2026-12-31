import os
import threading
from concurrent.futures import CancelledError
from typing import Callable, Optional

from pypdf import PdfWriter

from core.cancellation import check_cancelled
from core.operation_result import OperationResult
from core.utils.atomic_output import atomic_output
from core.utils.pandoc_batch import (
    PandocCancelToken,
    PandocCancelledError,
    allocate_output_paths,
    run_pandoc_batch,
)

_PAGE_SIZE = (595.28, 841.89)


def _pdf_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("\r", "")
    )


def _render_lines(lines: list[str]) -> bytes:
    """把纯文本排成单页 PDF；内置路径不追求排版，只保证内容可读、可搜索。"""
    leading = 16
    top = _PAGE_SIZE[1] - 60
    max_chars = 80

    wrapped: list[str] = []
    for line in lines:
        while len(line) > max_chars:
            wrapped.append(line[:max_chars])
            line = line[max_chars:]
        wrapped.append(line)

    body = ["BT", "/F1 11 Tf", f"{leading} TL", f"50 {top:.2f} Td"]
    for text in wrapped:
        body.append(f"({_pdf_escape(text)}) Tj T*")
    body.append("ET")
    stream = "\n".join(body).encode("latin-1", errors="replace")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_PAGE_SIZE[0]:.2f} "
            f"{_PAGE_SIZE[1]:.2f}] /Resources << /Font << /F1 4 0 R >> >> "
            "/Contents 5 0 R >>"
        ).encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, payload in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode("ascii") + payload + b"\nendobj\n"

    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_at}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


class MarkdownToPdf:
    """把 Markdown 内容导出为 PDF。

    引擎顺序与 GUI 一致：优先带 PDF 引擎的 Pandoc 插件，其次内置转换。
    内置路径用单页 Helvetica 排版，非 ASCII 字符会丢失，故只作为降级；
    CLI 通过 data.engine 报告实际使用的引擎，不把降级当增强。
    """

    def __init__(self, plugin_manager=None):
        self._plugin_manager = plugin_manager
        self._is_running = True
        self._cancel_token: Optional[PandocCancelToken] = None
        self.engine = ""

    def get_converter(self):
        if self._plugin_manager is None:
            return None
        return self._plugin_manager.get_preferred_plugin("markdown_to_pdf")

    def is_pandoc_ready(self) -> bool:
        converter = self.get_converter()
        if converter is None:
            return False
        return bool(getattr(converter, "has_pdf_engine", True))

    def stop(self) -> None:
        self._is_running = False
        token = self._cancel_token
        if token is not None:
            token.cancel()

    def convert(
        self,
        inputs: list[str],
        output_dir: Optional[str] = None,
        *,
        force_builtin: bool = False,
        require_pandoc: bool = False,
        max_workers: Optional[int] = None,
        on_log: Optional[Callable[[str], None]] = None,
        on_progress: Optional[Callable[[int, int, str], None]] = None,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> OperationResult:
        def log(message: str) -> None:
            if on_log:
                on_log(message)

        if not inputs:
            return OperationResult.failure("文件列表为空")

        converter = None
        pandoc_exe: Optional[str] = None
        pdf_engine: Optional[str] = None
        uses_pre_resolved = False

        if force_builtin:
            use_pandoc = False
        else:
            converter = self.get_converter()
            if converter is None:
                use_pandoc = False
            elif hasattr(converter, "resolve_pdf_runtime"):
                resolution = converter.resolve_pdf_runtime(skip_availability_check=True)
                use_pandoc = resolution.ready
                pandoc_exe = resolution.pandoc_exe
                pdf_engine = resolution.pdf_engine
                uses_pre_resolved = True
            else:
                use_pandoc = bool(getattr(converter, "has_pdf_engine", True))

        if require_pandoc and not use_pandoc:
            self.engine = ""
            return OperationResult.failure(
                "Pandoc 或 PDF 引擎不可用，请改用 --engine builtin",
                failed=len(inputs),
            )

        self.engine = "pandoc" if use_pandoc else "builtin"
        if use_pandoc:
            log(f"使用 {converter.display_name} 导出 PDF")
            return self._convert_with_pandoc_batch(
                inputs,
                output_dir,
                converter=converter,
                pandoc_exe=pandoc_exe,
                pdf_engine=pdf_engine,
                uses_pre_resolved=uses_pre_resolved,
                max_workers=max_workers,
                on_log=on_log,
                on_progress=on_progress,
                should_cancel=should_cancel,
            )

        log("Pandoc 或 PDF 引擎不可用，使用内置单页渲染；非 ASCII 字符会丢失")

        outputs: list[str] = []
        failed = 0
        total = len(inputs)

        for index, source in enumerate(inputs):
            if should_cancel and should_cancel():
                return OperationResult.cancelled(
                    outputs=tuple(outputs), succeeded=len(outputs), failed=failed
                )
            if on_progress:
                on_progress(index + 1, total, os.path.basename(source))

            try:
                target = self._target_path(source, output_dir)
                os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
                with open(source, encoding="utf-8") as handle:
                    lines = handle.read().splitlines()
                self._write_builtin_pdf(lines, target)
                outputs.append(target)
                log(f"✅ 成功: {os.path.basename(target)}")
            except CancelledError:
                raise
            except Exception as exc:
                failed += 1
                log(f"❌ 失败 {os.path.basename(source)}: {exc}")

        if failed:
            return OperationResult.failure(
                f"成功 {len(outputs)} 个，失败 {failed} 个",
                outputs=tuple(outputs),
                succeeded=len(outputs),
                failed=failed,
            )
        return OperationResult.success(
            f"成功转换 {len(outputs)} 个文件", outputs=tuple(outputs), succeeded=len(outputs)
        )

    def _convert_with_pandoc_batch(
        self,
        inputs: list[str],
        output_dir: Optional[str],
        *,
        converter,
        pandoc_exe: Optional[str],
        pdf_engine: Optional[str],
        uses_pre_resolved: bool,
        max_workers: Optional[int],
        on_log: Optional[Callable[[str], None]],
        on_progress: Optional[Callable[[int, int, str], None]],
        should_cancel: Optional[Callable[[], bool]],
    ) -> OperationResult:
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)

        targets = allocate_output_paths(inputs, output_dir, ".pdf")
        tasks = list(enumerate(zip(inputs, targets)))
        total = len(tasks)

        succeeded_by_index: dict[int, str] = {}
        succeeded_lock = threading.Lock()
        cancel_token = PandocCancelToken()
        self._cancel_token = cancel_token
        self._is_running = True

        def _should_stop() -> bool:
            if not self._is_running:
                return True
            if should_cancel is not None and should_cancel():
                return True
            return False

        def _worker(task, item_log: Callable[[str], None], token: PandocCancelToken) -> None:
            index, (source, target) = task
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            try:
                with open(source, encoding="utf-8") as handle:
                    content = handle.read()
                if uses_pre_resolved:
                    converter.convert(
                        content=content,
                        output_format="pdf",
                        output_path=target,
                        pandoc_exe=pandoc_exe,
                        pdf_engine=pdf_engine,
                        skip_availability_check=True,
                        cancel_token=token,
                    )
                else:
                    converter.convert(
                        content=content,
                        output_format="pdf",
                        output_path=target,
                    )
            except (PandocCancelledError, CancelledError):
                raise PandocCancelledError()
            except Exception as exc:
                if token.is_cancelled():
                    raise PandocCancelledError()
                err_msg = f"❌ 失败 {os.path.basename(source)}: {exc}"
                item_log(err_msg)
                raise RuntimeError(err_msg) from exc

            if token.is_cancelled():
                raise PandocCancelledError()

            with succeeded_lock:
                succeeded_by_index[index] = target
            item_log(f"✅ 成功: {os.path.basename(target)}")

        try:
            _, fail_count = run_pandoc_batch(
                tasks,
                _worker,
                max_workers=max_workers,
                cancel_token=cancel_token,
                should_stop=_should_stop,
                on_log=on_log,
                on_progress=on_progress,
                item_label=lambda task: os.path.basename(task[1][0]),
            )
        finally:
            self._cancel_token = None

        outputs = tuple(succeeded_by_index[i] for i in sorted(succeeded_by_index))
        succeeded = len(outputs)
        was_cancelled = (
            cancel_token.is_cancelled()
            or not self._is_running
            or (should_cancel is not None and should_cancel())
        )
        if was_cancelled and (succeeded + fail_count < total or cancel_token.is_cancelled()):
            return OperationResult.cancelled(
                outputs=outputs,
                succeeded=succeeded,
                failed=fail_count,
            )

        if fail_count:
            return OperationResult.failure(
                f"成功 {succeeded} 个，失败 {fail_count} 个",
                outputs=outputs,
                succeeded=succeeded,
                failed=fail_count,
            )
        return OperationResult.success(
            f"成功转换 {succeeded} 个文件",
            outputs=outputs,
            succeeded=succeeded,
        )

    def _target_path(self, source: str, output_dir: Optional[str]) -> str:
        name = os.path.splitext(os.path.basename(source))[0] + ".pdf"
        return os.path.join(output_dir, name) if output_dir else os.path.join(
            os.path.dirname(source), name
        )

    def _write_builtin_pdf(self, lines: list[str], target: str) -> None:
        with atomic_output(target) as handle:
            handle.write(_render_lines(lines))
