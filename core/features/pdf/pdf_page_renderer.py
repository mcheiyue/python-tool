"""
PDF 页面渲染模块 - 使用 PyMuPDF 将 PDF 页面渲染为图片
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import re
import threading
import traceback
from typing import List, Optional, Set, Tuple
import subprocess
import platform
import uuid

from pypdf import PdfReader

from core.external_tools.manager import ExternalToolManager
from core.utils.subprocess_paths import normalize_subprocess_path

try:
    import pymupdf
    PYMUPDF_AVAILABLE = True
except ImportError:
    PYMUPDF_AVAILABLE = False
    pymupdf = None


def _resolve_worker_count(total: int, max_workers: Optional[int] = None) -> int:
    """解析有界工作线程数：不超过任务数与并发上限的较小值，至少为 1。"""
    if total <= 0:
        return 1
    if max_workers is None:
        limit = os.cpu_count() or 1
    else:
        limit = int(max_workers)
    limit = max(1, limit)
    return min(total, limit)


def _split_page_range(start_page: int, end_page: int, max_chunks: int) -> List[Tuple[int, int]]:
    """将半开页面区间 [start_page, end_page) 均匀切分为最多 max_chunks 个连续非空分片。"""
    total_pages = end_page - start_page
    if total_pages <= 0:
        return []
    chunk_count = min(total_pages, max(1, max_chunks))
    base_size, remainder = divmod(total_pages, chunk_count)
    chunks: List[Tuple[int, int]] = []
    cursor = start_page
    for idx in range(chunk_count):
        chunk_size = base_size + (1 if idx < remainder else 0)
        if chunk_size > 0:
            chunks.append((cursor, cursor + chunk_size))
            cursor += chunk_size
    return chunks


_INVALID_DIR_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _sanitize_dir_component(name: str) -> str:
    """清理目录名片段中的非法路径字符及 Windows 禁止的尾部点/空格。"""
    cleaned = _INVALID_DIR_CHARS_RE.sub("_", name).strip(" .")
    if cleaned in ("", ".", ".."):
        return ""
    return cleaned


def _allocate_output_dirs(pdf_files: List[str], output_dir: str) -> List[str]:
    """为批次中的每个输入 PDF 预先分配唯一且确定性的输出子目录。

    - 文件名（stem）在批次内唯一（按大小写不敏感比较）时，严格保持 `<stem>_pages` 命名不变；
    - 存在同名或大小写不敏感冲突时，基于父目录名或序号追加确定性消歧后缀，
      并确保消歧结果在大小写不敏感语义下不与批次内其他输出目录冲突。
    """
    stems = [os.path.splitext(os.path.basename(p))[0] for p in pdf_files]
    default_names = [f"{stem}_pages" for stem in stems]
    default_counts = Counter(name.casefold() for name in default_names)

    allocated: List[str] = [""] * len(pdf_files)
    used_keys: Set[str] = set()

    # 先预留所有批次内唯一文件的默认 `<stem>_pages` 目录名，避免被消歧后缀占用
    for idx, default_name in enumerate(default_names):
        key = default_name.casefold()
        if default_counts[key] == 1:
            allocated[idx] = os.path.join(output_dir, default_name)
            used_keys.add(key)

    # 再按输入顺序为存在冲突的文件分配确定性的消歧目录名
    for idx, (pdf_path, default_name) in enumerate(zip(pdf_files, default_names)):
        if allocated[idx]:
            continue

        parent_raw = os.path.basename(os.path.dirname(os.path.normpath(pdf_path)))
        parent_tag = _sanitize_dir_component(parent_raw)

        if parent_tag:
            base_candidate = f"{default_name}_{parent_tag}"
            candidate = base_candidate
            seq = 2
            while candidate.casefold() in used_keys:
                candidate = f"{base_candidate}_{seq}"
                seq += 1
        else:
            seq = 1
            candidate = f"{default_name}_{seq}"
            while candidate.casefold() in used_keys:
                seq += 1
                candidate = f"{default_name}_{seq}"

        used_keys.add(candidate.casefold())
        allocated[idx] = os.path.join(output_dir, candidate)

    return allocated


class PDFPageRenderer:
    """PDF 页面渲染器 - 将 PDF 页面转换为图片"""

    # 支持的输出格式
    SUPPORTED_FORMATS = ['png', 'jpg', 'jpeg', 'webp']
    
    # 预设 DPI 选项
    DPI_OPTIONS = {
        '屏幕 (72 DPI)': 72,
        '标准 (150 DPI)': 150,
        '高清 (300 DPI)': 300,
        '印刷 (600 DPI)': 600,
    }
    
    def __init__(self):
        self._is_running = False
        self._stop_requested = False
        self._active_processes: Set[subprocess.Popen] = set()
        self._process_lock = threading.Lock()
        self.gs_tool = ExternalToolManager().get_tool("ghostscript")

    @property
    def _active_process(self) -> Optional[subprocess.Popen]:
        """兼容单进程访问属性：返回任意一个活跃子进程，若无则返回 None。"""
        with self._process_lock:
            return next(iter(self._active_processes), None)
    
    @staticmethod
    def is_available() -> bool:
        """检查 PyMuPDF 是否可用"""
        return PYMUPDF_AVAILABLE

    def is_gs_available(self) -> bool:
        """检查 Ghostscript 是否可用"""
        return self.gs_tool.check_installed() and not self.gs_tool.is_disabled

    def _count_pages_with_ghostscript(self, pdf_path: str) -> int:
        """在 PyMuPDF 不可用时使用 pypdf 统计 PDF 页数，避免通过 Ghostscript -c 执行 PostScript。"""
        try:
            with open(pdf_path, "rb") as stream:
                return len(PdfReader(stream).pages)
        except Exception:
            return 0
    
    @staticmethod
    def _terminate_process(process: Optional[subprocess.Popen]) -> None:
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except Exception:
                pass

    def _register_process(self, process: subprocess.Popen) -> bool:
        """线程安全地登记活跃子进程；若已请求停止则立即终止该子进程并返回 False。"""
        with self._process_lock:
            if self._stop_requested:
                should_terminate = True
            else:
                self._active_processes.add(process)
                should_terminate = False
        if should_terminate:
            self._terminate_process(process)
            return False
        return True

    def _unregister_process(self, process: subprocess.Popen) -> None:
        """线程安全地注销已结束的子进程。"""
        with self._process_lock:
            self._active_processes.discard(process)

    def stop(self):
        """停止当前任务，立即终止所有运行中的 Ghostscript 子进程"""
        with self._process_lock:
            self._is_running = False
            self._stop_requested = True
            processes = list(self._active_processes)
        for process in processes:
            self._terminate_process(process)
    
    def get_page_count(self, pdf_path: str) -> int:
        """获取 PDF 页数"""
        if not PYMUPDF_AVAILABLE:
            return 0
        try:
            doc = pymupdf.open(pdf_path)
            count = len(doc)
            doc.close()
            return count
        except Exception:
            return 0
    
    def get_page_info(self, pdf_path: str) -> List[dict]:
        """获取所有页面信息"""
        if not PYMUPDF_AVAILABLE:
            return []
        
        pages = []
        try:
            doc = pymupdf.open(pdf_path)
            for i, page in enumerate(doc):
                rect = page.rect
                pages.append({
                    'index': i,
                    'number': i + 1,
                    'width': rect.width,
                    'height': rect.height,
                    'rotation': page.rotation
                })
            doc.close()
        except Exception:
            pass
        return pages
    
    def render_with_ghostscript(
        self,
        pdf_path: str,
        page_num: int,
        output_path: str,
        dpi: int = 300,
        output_format: str = 'png',
        *,
        on_log=None,
    ) -> bool:
        """
        使用 Ghostscript 渲染单个页面
        """

        def log(msg):
            if on_log:
                on_log(msg)

        gs_path = self.gs_tool.get_path()
        if not gs_path:
            return False

        # 准备设备参数
        device_map = {
            'png': 'png16m',
            'jpg': 'jpeg',
            'jpeg': 'jpeg',
            'webp': 'png16m', # GS 原生不支持 webp，先转 png
        }
        
        fmt = output_format.lower()
        device = device_map.get(fmt, 'png16m')
        
        # 实际输出路径 (如果是 webp，先输出为 png)
        real_output = output_path
        if fmt == 'webp':
            real_output = output_path + ".png"

        safe_pdf_path = normalize_subprocess_path(pdf_path)
        safe_real_output = normalize_subprocess_path(real_output)

        # 构建命令
        # -dFirstPage=N -dLastPage=N (GS 页码从 1 开始)
        gs_page = page_num + 1
        
        cmd = [
            gs_path,
            "-dSAFER",
            "-dBATCH",
            "-dNOPAUSE",
            f"-dFirstPage={gs_page}",
            f"-dLastPage={gs_page}",
            f"-sDEVICE={device}",
            f"-r{dpi}",
            f"-sOutputFile={safe_real_output}",
            "--",
            safe_pdf_path,
        ]
        
        try:
            # Windows 下隐藏窗口
            startupinfo = None
            if platform.system() == 'Windows':
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                startupinfo=startupinfo
            )
            stdout, stderr = process.communicate()
            
            if process.returncode != 0:
                log(f"Ghostscript 错误: {stderr.decode('utf-8', errors='ignore')}")
                return False

            # 如果目标是 webp，需要转换 (利用 Pillow)
            if fmt == 'webp':
                try:
                    from PIL import Image
                    img = Image.open(real_output)
                    img.save(output_path, 'WEBP')
                    img.close()
                    os.remove(real_output)
                except ImportError:
                    log("缺少 Pillow 库，无法转换为 WebP")
                    return False
                except Exception as e:
                    log(f"WebP 转换失败: {e}")
                    return False
            
            return True
            
        except Exception as e:
            log(f"Ghostscript 执行异常: {e}")
            return False

    @staticmethod
    def _cleanup_staging_files(output_dir: str, staging_prefix: str) -> None:
        """清理批量 Ghostscript 渲染残留的临时暂存文件。"""
        if not staging_prefix or not os.path.isdir(output_dir):
            return
        try:
            for entry in os.listdir(output_dir):
                if entry.startswith(staging_prefix):
                    try:
                        os.remove(os.path.join(output_dir, entry))
                    except OSError:
                        pass
        except OSError:
            pass

    def render_range_with_ghostscript(
        self,
        pdf_path: str,
        start_page: int,
        end_page: int,
        output_dir: str,
        dpi: int = 300,
        output_format: str = 'png',
        *,
        webp_max_workers: Optional[int] = None,
        on_log=None,
    ) -> bool:
        """
        使用单个 Ghostscript 进程批量渲染连续页面范围 [start_page, end_page)（0-based 半开区间）。
        """

        def log(msg):
            if on_log:
                on_log(msg)

        if start_page < 0 or end_page <= start_page:
            return False

        if self._stop_requested:
            return False

        gs_path = self.gs_tool.get_path()
        if not gs_path:
            return False

        device_map = {
            'png': 'png16m',
            'jpg': 'jpeg',
            'jpeg': 'jpeg',
            'webp': 'png16m',  # GS 原生不支持 webp，先转 png
        }

        fmt = output_format.lower()
        device = device_map.get(fmt, 'png16m')
        needs_staging = start_page > 0 or fmt == 'webp'

        os.makedirs(output_dir, exist_ok=True)
        safe_pdf_path = normalize_subprocess_path(pdf_path)
        safe_output_dir = normalize_subprocess_path(output_dir)
        gs_output_dir = safe_output_dir.replace('%', '%%')

        staging_prefix: Optional[str] = None
        staging_ext = 'png' if fmt == 'webp' else output_format
        if needs_staging:
            staging_prefix = f".gs_stage_{uuid.uuid4().hex[:8]}_"
            gs_output_pattern = os.path.join(gs_output_dir, f"{staging_prefix}%04d.{staging_ext}")
        else:
            gs_output_pattern = os.path.join(gs_output_dir, f"page_%04d.{output_format}")

        cmd = [
            gs_path,
            "-dSAFER",
            "-dBATCH",
            "-dNOPAUSE",
            f"-dFirstPage={start_page + 1}",
            f"-dLastPage={end_page}",
            f"-sDEVICE={device}",
            f"-r{dpi}",
            f"-sOutputFile={gs_output_pattern}",
            "--",
            safe_pdf_path,
        ]

        try:
            startupinfo = None
            if platform.system() == 'Windows':
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                startupinfo=startupinfo,
            )
            if not self._register_process(process):
                try:
                    process.communicate()
                except Exception:
                    pass
                return False

            try:
                stdout, stderr = process.communicate()
            finally:
                self._unregister_process(process)

            if self._stop_requested:
                return False

            if process.returncode != 0:
                log(f"Ghostscript 错误: {stderr.decode('utf-8', errors='ignore')}")
                return False

            expected_count = end_page - start_page

            if needs_staging:
                if fmt == 'webp':
                    try:
                        from PIL import Image
                        image_cls = Image
                    except ImportError:
                        log("缺少 Pillow 库，无法转换为 WebP")
                        return False

                    conversion_pairs: List[Tuple[str, str]] = []
                    for offset in range(expected_count):
                        if self._stop_requested:
                            return False
                        staged_path = os.path.join(
                            output_dir, f"{staging_prefix}{offset + 1:04d}.{staging_ext}"
                        )
                        final_path = os.path.join(
                            output_dir, f"page_{start_page + offset + 1:04d}.{output_format}"
                        )
                        if not os.path.exists(staged_path):
                            log(f"Ghostscript 输出缺失: {os.path.basename(staged_path)}")
                            return False
                        conversion_pairs.append((staged_path, final_path))

                    def _convert_staged_to_webp(staged_path: str, final_path: str) -> None:
                        if self._stop_requested:
                            return
                        with image_cls.open(staged_path) as img:
                            img.save(final_path, 'WEBP')
                        try:
                            os.remove(staged_path)
                        except OSError:
                            pass

                    webp_workers = _resolve_worker_count(len(conversion_pairs), webp_max_workers)
                    if webp_workers <= 1:
                        for staged_path, final_path in conversion_pairs:
                            if self._stop_requested:
                                return False
                            try:
                                _convert_staged_to_webp(staged_path, final_path)
                            except Exception as e:
                                log(f"WebP 转换失败: {e}")
                                return False
                    else:
                        with ThreadPoolExecutor(max_workers=webp_workers) as webp_executor:
                            webp_futures = [
                                webp_executor.submit(_convert_staged_to_webp, staged_path, final_path)
                                for staged_path, final_path in conversion_pairs
                            ]
                            for future in as_completed(webp_futures):
                                if self._stop_requested:
                                    for pending in webp_futures:
                                        pending.cancel()
                                    return False
                                try:
                                    future.result()
                                except Exception as e:
                                    for pending in webp_futures:
                                        pending.cancel()
                                    log(f"WebP 转换失败: {e}")
                                    return False

                    if self._stop_requested:
                        return False
                else:
                    for offset in range(expected_count):
                        if self._stop_requested:
                            return False
                        staged_path = os.path.join(
                            output_dir, f"{staging_prefix}{offset + 1:04d}.{staging_ext}"
                        )
                        final_path = os.path.join(
                            output_dir, f"page_{start_page + offset + 1:04d}.{output_format}"
                        )
                        if not os.path.exists(staged_path):
                            log(f"Ghostscript 输出缺失: {os.path.basename(staged_path)}")
                            return False
                        os.replace(staged_path, final_path)
            else:
                for page_num in range(start_page, end_page):
                    output_name = f"page_{page_num + 1:04d}.{output_format}"
                    if not os.path.exists(os.path.join(output_dir, output_name)):
                        log(f"Ghostscript 输出缺失: {output_name}")
                        return False

            return True
        except Exception as e:
            log(f"Ghostscript 执行异常: {e}")
            return False
        finally:
            if staging_prefix is not None:
                self._cleanup_staging_files(output_dir, staging_prefix)

    def _render_single_file(
        self,
        file_idx: int,
        total_files: int,
        pdf_path: str,
        file_out_dir: str,
        dpi: int,
        output_format: str,
        page_range: Optional[Tuple[int, int]],
        gs_enabled: bool,
        page_max_workers: int,
        log,
    ) -> Tuple[str, str]:
        """在工作线程中渲染单个 PDF 文件，隔离 PyMuPDF 文档句柄并保证目录创建安全。"""
        file_name = os.path.basename(pdf_path)
        if not self._is_running or self._stop_requested:
            return ("stopped", file_name)

        log(f"\n--- 处理文件 [{file_idx + 1}/{total_files}]: {file_name} ---")

        if not pdf_path.lower().endswith('.pdf'):
            log("❌ 跳过: 不是有效的 PDF 文件")
            return ("fail", file_name)

        if not os.path.exists(pdf_path):
            log("❌ 跳过: 文件不存在")
            return ("fail", file_name)

        doc = None
        try:
            if gs_enabled:
                page_count = self._count_pages_with_ghostscript(pdf_path)
            else:
                doc = pymupdf.open(pdf_path) if PYMUPDF_AVAILABLE else None
                page_count = len(doc) if doc is not None else 0

            # 确定页面范围
            start_page = 0
            end_page = page_count
            if page_range:
                start_page = max(0, page_range[0])
                end_page = min(page_count, page_range[1])

            # 使用预先分配的唯一子目录，避免同名 PDF 并发写入冲突
            os.makedirs(file_out_dir, exist_ok=True)

            rendered_count = 0
            gs_succeeded = False

            # 1. 优先尝试单个 Ghostscript 进程批量渲染连续页面范围
            if gs_enabled and start_page < end_page:
                gs_succeeded = self.render_range_with_ghostscript(
                    pdf_path,
                    start_page,
                    end_page,
                    file_out_dir,
                    dpi,
                    output_format,
                    webp_max_workers=page_max_workers,
                    on_log=log,
                )
                if gs_succeeded:
                    for page_num in range(start_page, end_page):
                        output_name = f"page_{page_num + 1:04d}.{output_format}"
                        if os.path.exists(os.path.join(file_out_dir, output_name)):
                            rendered_count += 1
                            log(f"  渲染: 第 {page_num + 1} 页 -> {output_name}")

            # 2. 仅当未启用 Ghostscript 或 Ghostscript 渲染失败时，延迟回退到 PyMuPDF
            should_fallback = (
                not gs_succeeded
                and self._is_running
                and not self._stop_requested
                and PYMUPDF_AVAILABLE
                and (start_page < end_page or (gs_enabled and page_count == 0))
            )
            if should_fallback:
                if doc is None and gs_enabled and page_count == 0:
                    doc = pymupdf.open(pdf_path)
                    page_count = len(doc)
                    start_page = 0
                    end_page = page_count
                    if page_range:
                        start_page = max(0, page_range[0])
                        end_page = min(page_count, page_range[1])

                if start_page < end_page:
                    zoom = dpi / 72.0
                    fmt_lower = output_format.lower()
                    image_cls = None
                    if fmt_lower == 'webp':
                        from PIL import Image
                        image_cls = Image
                    else:
                        try:
                            from PIL import Image
                            image_cls = Image
                        except ImportError:
                            image_cls = None

                    def _save_page(page, page_num: int, mat) -> None:
                        output_name = f"page_{page_num + 1:04d}.{output_format}"
                        output_path = os.path.join(file_out_dir, output_name)

                        pix = page.get_pixmap(matrix=mat)

                        if fmt_lower == 'webp':
                            image = image_cls.frombytes("RGB", (pix.width, pix.height), pix.samples)
                            image.save(output_path, "WEBP")
                        elif fmt_lower in ['jpg', 'jpeg']:
                            if image_cls is not None and pix.n in (1, 3, 4):
                                mode = {1: "L", 3: "RGB", 4: "RGBA"}[pix.n]
                                image = image_cls.frombytes(mode, (pix.width, pix.height), pix.samples)
                                if mode == "RGBA":
                                    image = image.convert("RGB")
                                image.save(output_path, "JPEG", quality=95)
                            else:
                                pix.save(output_path, output='jpeg', jpg_quality=95)
                        elif fmt_lower == 'png':
                            if image_cls is not None and pix.n in (1, 3, 4):
                                mode = {1: "L", 3: "RGB", 4: "RGBA"}[pix.n]
                                image = image_cls.frombytes(mode, (pix.width, pix.height), pix.samples)
                                image.save(output_path, "PNG")
                            else:
                                pix.save(output_path)
                        else:
                            pix.save(output_path)

                        log(f"  渲染: 第 {page_num + 1} 页 -> {output_name}")

                    page_workers = _resolve_worker_count(end_page - start_page, page_max_workers)
                    if page_workers <= 1:
                        if doc is None:
                            doc = pymupdf.open(pdf_path)
                        mat = pymupdf.Matrix(zoom, zoom)
                        for page_num in range(start_page, end_page):
                            if not self._is_running or self._stop_requested:
                                break
                            _save_page(doc[page_num], page_num, mat)
                            rendered_count += 1
                    else:
                        if doc is not None:
                            doc.close()
                            doc = None

                        chunks = _split_page_range(start_page, end_page, page_workers)
                        chunk_failed = threading.Event()

                        def _render_page_chunk(chunk_start: int, chunk_end: int) -> int:
                            if not self._is_running or self._stop_requested or chunk_failed.is_set():
                                return 0
                            chunk_doc = pymupdf.open(pdf_path)
                            chunk_rendered = 0
                            try:
                                chunk_mat = pymupdf.Matrix(zoom, zoom)
                                for page_num in range(chunk_start, chunk_end):
                                    if (
                                        not self._is_running
                                        or self._stop_requested
                                        or chunk_failed.is_set()
                                    ):
                                        break
                                    _save_page(chunk_doc[page_num], page_num, chunk_mat)
                                    chunk_rendered += 1
                            finally:
                                chunk_doc.close()
                            return chunk_rendered

                        with ThreadPoolExecutor(max_workers=page_workers) as page_executor:
                            chunk_futures = [
                                page_executor.submit(_render_page_chunk, c_start, c_end)
                                for c_start, c_end in chunks
                            ]
                            for future in as_completed(chunk_futures):
                                if future.cancelled():
                                    continue
                                try:
                                    rendered_count += future.result()
                                except Exception:
                                    chunk_failed.set()
                                    for pending in chunk_futures:
                                        if not pending.done():
                                            pending.cancel()
                                    raise
                                if not self._is_running or self._stop_requested:
                                    for pending in chunk_futures:
                                        if not pending.done():
                                            pending.cancel()

            if rendered_count > 0:
                log(f"✅ 完成: 渲染了 {rendered_count} 页 -> {file_out_dir}")
                return ("ok", file_name)

            log("ℹ️ 未渲染任何页面")
            try:
                if os.path.exists(file_out_dir) and not os.listdir(file_out_dir):
                    os.rmdir(file_out_dir)
            except OSError:
                pass
            return ("fail", file_name)

        except Exception:
            error_trace = traceback.format_exc()
            log(f"❌ 处理失败:\n{error_trace}")
            return ("fail", file_name)
        finally:
            if doc is not None:
                doc.close()

    def render_all(
        self,
        pdf_files: List[str],
        output_dir: str,
        dpi: int = 300,
        output_format: str = 'png',
        page_range: Optional[Tuple[int, int]] = None,
        use_ghostscript: bool = False,
        *,
        max_workers: Optional[int] = None,
        on_log=None,
        on_progress=None,
        on_finished=None,
    ):
        """
        批量渲染多个 PDF 的所有页面

        Args:
            pdf_files: PDF 文件路径列表
            output_dir: 输出目录
            dpi: 渲染分辨率
            output_format: 输出格式
            page_range: 页面范围 (start, end)，None 表示全部
            use_ghostscript: 是否优先使用 Ghostscript
            max_workers: 可选最大并发工作线程数（默认按 CPU 核数与文件数较小值限制）
        """
        callback_lock = threading.Lock()

        def log(msg):
            if on_log:
                with callback_lock:
                    on_log(msg)

        def progress(curr, total, message):
            if on_progress:
                with callback_lock:
                    on_progress(curr, total, message)

        def finished(ok, fail):
            if on_finished:
                with callback_lock:
                    on_finished(ok, fail)

        # 批处理开始时仅检查一次 Ghostscript 可用性
        gs_enabled = bool(use_ghostscript and self.is_gs_available())

        # 只要有一个引擎可用就行
        if not PYMUPDF_AVAILABLE and not gs_enabled:
            log("错误: 未找到可用的 PDF 渲染引擎 (PyMuPDF 或 Ghostscript)")
            finished(0, len(pdf_files))
            return

        if not pdf_files:
            finished(0, 0)
            return

        with self._process_lock:
            self._is_running = True
            self._stop_requested = False

        success_count = 0
        fail_count = 0
        completed = 0
        stop_logged = False
        total_files = len(pdf_files)
        cpu_budget = max(1, (os.cpu_count() or 1) if max_workers is None else int(max_workers))
        file_workers = _resolve_worker_count(total_files, cpu_budget)
        # 共享每文件子任务并发预算（Ghostscript WebP 转换与 PyMuPDF 页面分片渲染），确保 file_workers * page_max_workers <= cpu_budget
        page_max_workers = max(1, cpu_budget // file_workers)

        # 在提交线程池前为每个输入 PDF 预分配唯一的输出目录
        file_out_dirs = _allocate_output_dirs(pdf_files, output_dir)

        log(f"开始任务: 处理 {total_files} 个 PDF 文件")
        log(f"渲染设置: DPI={dpi}, 格式={output_format.upper()}")
        progress(0, total_files, f"正在处理: {os.path.basename(pdf_files[0])}")

        try:
            with ThreadPoolExecutor(max_workers=file_workers) as executor:
                futures = [
                    executor.submit(
                        self._render_single_file,
                        file_idx,
                        total_files,
                        pdf_path,
                        file_out_dir,
                        dpi,
                        output_format,
                        page_range,
                        gs_enabled,
                        page_max_workers,
                        log,
                    )
                    for file_idx, (pdf_path, file_out_dir) in enumerate(zip(pdf_files, file_out_dirs))
                ]

                for future in as_completed(futures):
                    if future.cancelled():
                        if not stop_logged:
                            log("任务已停止")
                            stop_logged = True
                        continue

                    status, file_name = future.result()
                    if status == "stopped":
                        if not stop_logged:
                            log("任务已停止")
                            stop_logged = True
                        for pending in futures:
                            if not pending.done():
                                pending.cancel()
                        continue

                    completed += 1
                    if status == "ok":
                        success_count += 1
                    else:
                        fail_count += 1

                    if self._stop_requested or not self._is_running:
                        if not stop_logged:
                            log("任务已停止")
                            stop_logged = True
                        for pending in futures:
                            if not pending.done():
                                pending.cancel()
                    elif completed < total_files:
                        progress(completed, total_files, f"已完成: {file_name}")
        finally:
            with self._process_lock:
                self._is_running = False
                self._stop_requested = False

        progress(total_files, total_files, "完成")
        finished(success_count, fail_count)