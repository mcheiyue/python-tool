import os
import stat
import tempfile
from pathlib import Path


class CodeExtractor:
    @staticmethod
    def _is_link_or_junction(path):
        if os.path.islink(path):
            return True
        is_junction = getattr(os.path, "isjunction", None)
        return bool(is_junction and is_junction(path))

    @classmethod
    def _is_safe_dir(cls, dir_path, resolved_root, log):
        if cls._is_link_or_junction(dir_path):
            log(f"跳过符号链接目录: {dir_path}")
            return False
        try:
            resolved_dir = Path(dir_path).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            log(f"跳过无法解析的目录: {dir_path} ({exc})")
            return False
        if not resolved_dir.is_relative_to(resolved_root):
            log(f"跳过根目录外目录: {dir_path}")
            return False
        return True

    @classmethod
    def _is_safe_target(cls, file_path, resolved_root, log):
        if cls._is_link_or_junction(file_path):
            log(f"跳过符号链接: {file_path}")
            return False
        try:
            resolved_path = Path(file_path).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            log(f"跳过无法解析的文件: {file_path} ({exc})")
            return False
        if not resolved_path.is_relative_to(resolved_root):
            log(f"跳过根目录外路径: {file_path}")
            return False
        try:
            st = os.lstat(file_path)
        except OSError as exc:
            log(f"跳过无法访问的文件: {file_path} ({exc})")
            return False
        if not stat.S_ISREG(st.st_mode):
            log(f"跳过非普通文件: {file_path}")
            return False
        return True

    @staticmethod
    def _open_nofollow(path, flags):
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags | nofollow)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise OSError(f"目标不是普通文件: {path}")
        except Exception:
            os.close(fd)
            raise
        return fd

    def extract(self, root_dir, extensions, output_path, *, on_log=None, on_finished=None):
        def log(msg):
            if on_log:
                on_log(msg)

        def finished(ok, msg):
            if on_finished:
                on_finished(ok, msg)

        try:
            resolved_root = Path(root_dir).resolve()
            # extensions example: ['.c', '.h', '.py']
            targets = []
            for root, dirs, files in os.walk(root_dir, followlinks=False):
                dirs[:] = [
                    d for d in dirs
                    if self._is_safe_dir(os.path.join(root, d), resolved_root, log)
                ]
                for file in files:
                    if not any(file.lower().endswith(ext.lower()) for ext in extensions):
                        continue
                    file_path = os.path.join(root, file)
                    if self._is_safe_target(file_path, resolved_root, log):
                        targets.append(file_path)

            if not targets:
                finished(False, "未找到匹配的文件，未写入任何内容")
                return
            if os.path.exists(output_path) and any(
                os.path.samefile(output_path, source) for source in targets
            ):
                finished(False, "输出文件不能是待提取的输入文件")
                return
            # 同盘暂存并替换，读取中断时保留用户原有文件。
            with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(output_path))) as staging:
                pending = os.path.join(staging, "merged.txt")
                with open(pending, 'w', encoding='utf-8') as out:
                    for file_path in targets:
                        if not self._is_safe_target(file_path, resolved_root, log):
                            raise OSError(f"拒绝读取不安全路径: {file_path}")
                        log(f"处理: {file_path}")

                        # 读取内容（在支持的平台上启用 O_NOFOLLOW，避免跟随打开瞬间替换的符号链接）
                        with open(
                            file_path,
                            'r',
                            encoding='utf-8',
                            errors='ignore',
                            opener=self._open_nofollow,
                        ) as f:
                            content = f.read()

                        # 写入分隔符和文件名
                        out.write(f"\n{'='*50}\n")
                        out.write(f"File: {file_path}\n")
                        out.write(f"{'='*50}\n\n")
                        out.write(content)
                        out.write("\n\n")
                os.replace(pending, output_path)
            finished(True, f"已合并 {len(targets)} 个文件到 {output_path}")
        except OSError as e:
            finished(False, str(e))
