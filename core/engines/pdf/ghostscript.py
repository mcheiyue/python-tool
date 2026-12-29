from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import subprocess
from core.utils.subprocess_paths import normalize_subprocess_path
from .base import BasePdfCompressor

def _decode_stderr(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("gbk", errors="replace")

def _resolve_worker_count(total: int, max_workers=None) -> int:
    if max_workers is None:
        limit = os.cpu_count() or 1
    else:
        limit = int(max_workers)
    limit = max(1, limit)
    return min(total, limit)

class GhostscriptCompressor(BasePdfCompressor):
    """基于 Ghostscript 的 PDF 压缩实现"""

    def _compress_single(self, idx: int, path: str, gs_path: str, quality: str):
        name = os.path.basename(path)
        if not self._is_running:
            return ("stopped", idx, name, None, None)

        try:
            # 准备输出路径（并发安全创建输出目录）
            parent_dir = os.path.dirname(path)
            output_dir = os.path.join(parent_dir, "Compressed")
            os.makedirs(output_dir, exist_ok=True)

            name_root, _ = os.path.splitext(name)
            output_path = os.path.join(output_dir, f"{name_root}_compressed.pdf")

            # 构建 Ghostscript 命令
            safe_input_path = normalize_subprocess_path(path)
            safe_output_path = normalize_subprocess_path(output_path)
            cmd = [
                gs_path,
                "-dSAFER",
                "-sDEVICE=pdfwrite",
                "-dCompatibilityLevel=1.4",
                f"-dPDFSETTINGS={quality}",
                "-dNOPAUSE",
                "-dQUIET",
                "-dBATCH",
                f"-sOutputFile={safe_output_path}",
                "--",
                safe_input_path,
            ]

            if not self._is_running:
                return ("stopped", idx, name, None, None)

            # 执行命令 (Windows 下隐藏控制台窗口，添加超时控制)
            startupinfo = None
            if os.name == 'nt':
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                startupinfo=startupinfo
            )
            if not self._register_process(process):
                try:
                    process.communicate()
                except Exception:
                    pass
                return ("stopped", idx, name, None, None)

            # 添加超时控制：每个 PDF 最多处理 60 秒
            try:
                stdout, stderr = process.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except OSError:
                    pass
                try:
                    process.communicate()  # 清理僵尸进程
                except Exception:
                    pass
                if not self._is_running:
                    return ("stopped", idx, name, None, None)
                return ("timeout", idx, name, None, f"❌ 超时 {name}: 处理时间超过 60 秒")
            finally:
                self._unregister_process(process)

            if process.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
                return ("ok", idx, name, output_path, f"✅ 成功: {os.path.basename(output_path)}")

            if not self._is_running:
                return ("stopped", idx, name, None, None)

            err_msg = _decode_stderr(stderr) if stderr else "未知错误"
            return ("fail", idx, name, None, f"❌ 失败 {name}: {err_msg}")

        except Exception as e:
            if not self._is_running:
                return ("stopped", idx, name, None, None)
            return ("error", idx, name, None, f"🔥 异常 {name}: {str(e)}")

    def compress(self, files: list, quality: str, **kwargs):
        """
        :param files: 文件列表
        :param quality: 压缩质量 (/screen, /ebook 等)
        :param kwargs: 支持 gs_path（Ghostscript 路径）与可选的 max_workers（最大并行工作线程数）
        :return: 实际生成的压缩文件路径列表（按输入文件顺序）
        """
        gs_path = kwargs.get('gs_path')

        if not gs_path or not os.path.exists(gs_path):
            self.log.emit(f"❌ 未找到 Ghostscript 路径: {gs_path}")
            self.finished.emit(0, len(files))
            return []

        total = len(files)
        if total == 0:
            with self._process_lock:
                self._is_running = False
            self.finished.emit(0, 0)
            return []

        with self._process_lock:
            self._is_running = True

        success = 0
        fail = 0
        completed = 0
        stop_logged = False
        produced_by_index = {}
        worker_count = _resolve_worker_count(total, kwargs.get('max_workers'))

        try:
            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                futures = [
                    executor.submit(self._compress_single, idx, path, gs_path, quality)
                    for idx, path in enumerate(files)
                ]

                for future in as_completed(futures):
                    if future.cancelled():
                        if not stop_logged:
                            self.log.emit("任务停止")
                            stop_logged = True
                        continue

                    status, idx, name, output_path, message = future.result()
                    if status == "stopped":
                        if not stop_logged:
                            self.log.emit("任务停止")
                            stop_logged = True
                        for pending in futures:
                            if not pending.done():
                                pending.cancel()
                        continue

                    completed += 1
                    self.progress.emit(completed, total, name)
                    self.log.emit(f"正在压缩 ({completed}/{total}): {name}")

                    if status == "ok":
                        success += 1
                        produced_by_index[idx] = output_path
                        self.log.emit(message)
                    else:
                        fail += 1
                        if message:
                            self.log.emit(message)
        finally:
            with self._process_lock:
                self._is_running = False

        produced = [produced_by_index[idx] for idx in sorted(produced_by_index)]
        self.finished.emit(success, fail)
        return produced
