import os
import subprocess
from core.utils.subprocess_paths import normalize_subprocess_path
from .base import BasePdfCompressor

def _decode_stderr(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("gbk", errors="replace")

class GhostscriptCompressor(BasePdfCompressor):
    """基于 Ghostscript 的 PDF 压缩实现"""

    def compress(self, files: list, quality: str, **kwargs):
        """
        :param files: 文件列表
        :param quality: 压缩质量 (/screen, /ebook 等)
        :return: 实际生成的压缩文件路径列表
        """
        gs_path = kwargs.get('gs_path')

        if not gs_path or not os.path.exists(gs_path):
            self.log.emit(f"❌ 未找到 Ghostscript 路径: {gs_path}")
            self.finished.emit(0, len(files))
            return []

        self._is_running = True
        total = len(files)
        success = 0
        fail = 0
        produced = []

        for idx, path in enumerate(files):
            if not self._is_running:
                self.log.emit("任务停止")
                break

            name = os.path.basename(path)
            self.progress.emit(idx + 1, total, name)
            self.log.emit(f"正在压缩 ({idx + 1}/{total}): {name}")

            try:
                # 准备输出路径
                parent_dir = os.path.dirname(path)
                output_dir = os.path.join(parent_dir, "Compressed")
                if not os.path.exists(output_dir):
                    os.makedirs(output_dir)
                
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
                self._process = process
                
                # 添加超时控制：每个 PDF 最多处理 60 秒
                try:
                    stdout, stderr = process.communicate(timeout=60)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()  # 清理僵尸进程
                    fail += 1
                    self.log.emit(f"❌ 超时 {name}: 处理时间超过 60 秒")
                    continue
                finally:
                    self._process = None
                
                if process.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
                    success += 1
                    produced.append(output_path)
                    self.log.emit(f"✅ 成功: {os.path.basename(output_path)}")
                else:
                    fail += 1
                    err_msg = _decode_stderr(stderr) if stderr else "未知错误"
                    self.log.emit(f"❌ 失败 {name}: {err_msg}")

            except Exception as e:
                fail += 1
                self.log.emit(f"🔥 异常 {name}: {str(e)}")

        self.finished.emit(success, fail)
        self._is_running = False
        return produced
