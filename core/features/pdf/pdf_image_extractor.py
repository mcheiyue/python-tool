import os
import re
from concurrent.futures import CancelledError
from pathlib import Path
from pypdf import PdfReader

from core.batch import run as batch_run
from core.cancellation import check_cancelled
from core.operation_result import OperationResult
from core.utils.atomic_output import atomic_output

_UNSAFE_FILENAME_CHARS_RE = re.compile(r"[^A-Za-z0-9._-]")
_SAFE_EXT_RE = re.compile(r"^[A-Za-z0-9]{1,10}$")


def _sanitize_image_name(raw_name: str | None) -> str:
    """将 PDF 内嵌图片名称清理为安全的单层文件名（跨 Windows 与 POSIX）。"""
    if not raw_name:
        return "image.bin"

    # 同时剥离 POSIX '/' 与 Windows '\' 路径分隔符及所有目录层级
    base = str(raw_name).replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not base:
        return "image.bin"

    # 将 [A-Za-z0-9._-] 之外的不安全字符替换为 '_'
    cleaned = _UNSAFE_FILENAME_CHARS_RE.sub("_", base)

    if "." in cleaned:
        raw_stem, raw_ext = cleaned.rsplit(".", 1)
        stem = raw_stem.strip(". ")
        ext = raw_ext.strip(". ")
        if stem:
            return f"{stem}.{ext}" if ext else stem
        if _SAFE_EXT_RE.fullmatch(ext):
            return f"image.{ext}"
        return "image.bin"

    stem = cleaned.strip(". ")
    return stem or "image.bin"


def _resolve_contained_image_path(file_out_dir: str | Path, img_name: str) -> Path:
    """解析目标输出路径并校验其严格落在 file_out_dir 目录内。"""
    resolved_out_dir = Path(file_out_dir).resolve()
    resolved_img_path = Path(os.path.join(str(file_out_dir), img_name)).resolve()
    if (
        resolved_img_path.parent != resolved_out_dir
        or not resolved_img_path.is_relative_to(resolved_out_dir)
    ):
        raise ValueError(f"图片输出路径越界: {img_name}")
    return resolved_img_path


class PDFImageExtractor:
    def extract(self, files, output_dir, *, on_log=None, on_progress=None, on_finished=None, should_cancel=None):
        """
        从 PDF 中提取图片
        :param files: PDF 文件列表
        :param output_dir: 输出目录
        """

        def log(msg):
            if on_log:
                on_log(msg)

        outputs = []

        def worker(file_path):
            check_cancelled(should_cancel)
            file_name = os.path.basename(file_path)
            if not file_path.lower().endswith('.pdf'):
                raise ValueError("不是有效的 PDF 文件")

            reader = PdfReader(file_path)
            base_name = os.path.splitext(file_name)[0]

            file_out_dir = os.path.join(output_dir, base_name + "_images")
            if not os.path.exists(file_out_dir):
                os.makedirs(file_out_dir)

            img_count = 0
            for p_idx, page in enumerate(reader.pages):
                check_cancelled(should_cancel)
                try:
                    for img_idx, image in enumerate(page.images):
                        check_cancelled(should_cancel)
                        safe_name = _sanitize_image_name(image.name)
                        img_name = f"page{p_idx+1}_img{img_idx+1}_{safe_name}"
                        resolved_img_path = _resolve_contained_image_path(file_out_dir, img_name)

                        with atomic_output(resolved_img_path, should_cancel=should_cancel) as f_img:
                            f_img.write(image.data)

                        img_count += 1
                        outputs.append(str(resolved_img_path))
                        log(f"  提取: {img_name}")
                except CancelledError:
                    raise
                except Exception as e:
                    log(f"  ⚠️ 第 {p_idx+1} 页提取警告: {str(e)}")

            if img_count > 0:
                log(f"✅ 完成: 提取了 {img_count} 张图片 -> {file_out_dir}")
            else:
                log(f"ℹ️ 该文件未发现图片")
                if os.path.exists(file_out_dir) and not os.listdir(file_out_dir):
                    os.rmdir(file_out_dir)

        completed_success = 0
        completed_fail = 0

        def counted_worker(file_path):
            nonlocal completed_success, completed_fail
            try:
                worker(file_path)
            except CancelledError:
                raise
            except Exception:
                completed_fail += 1
                raise
            completed_success += 1

        log(f"开始任务: 处理 {len(files)} 个文件")
        try:
            check_cancelled(should_cancel)
            success, fail = batch_run(files, counted_worker, on_progress=on_progress, on_log=log, should_stop=should_cancel)
            if success < len(files) and should_cancel and should_cancel():
                return OperationResult.cancelled(
                    "提取已取消，已完成的图片予以保留",
                    outputs=tuple(outputs),
                    succeeded=success,
                    failed=fail,
                )
        except CancelledError:
            return OperationResult.cancelled(
                "提取已取消，已完成的图片予以保留",
                outputs=tuple(outputs),
                succeeded=completed_success,
                failed=completed_fail,
            )
        result = OperationResult.success(
            f"成功处理 {success} 个文件" if fail == 0 else f"成功 {success} 个，失败 {fail} 个",
            outputs=tuple(outputs),
            succeeded=success,
            failed=fail,
        ) if fail == 0 else OperationResult.failure(
            f"成功 {success} 个，失败 {fail} 个",
            outputs=tuple(outputs),
            succeeded=success,
            failed=fail,
        )
        if on_finished:
            on_finished(success, fail)
        return result
