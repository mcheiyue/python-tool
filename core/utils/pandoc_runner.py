"""共享的 Pandoc 子进程执行辅助模块（纯 Python、零 Qt）。"""

from __future__ import annotations

import subprocess
from typing import Callable, Optional, Sequence


def run_pandoc(
    pandoc_tool,
    args: Sequence[str],
    *,
    on_log: Optional[Callable[[str], None]] = None,
) -> bool:
    """使用给定的 ``pandoc_tool`` 实例执行 Pandoc 命令并统一处理错误日志。

    Args:
        pandoc_tool: 提供 ``get_path()`` 方法的 Pandoc 工具对象（兼容测试替身）。
        args: 传递给 Pandoc 的命令行参数序列（不含可执行文件路径）。
        on_log: 可选日志回调 ``(message: str) -> None``。

    Returns:
        命令成功返回 ``True``；工具缺失或执行失败返回 ``False``。
    """
    if pandoc_tool is None:
        return False

    pandoc_path = pandoc_tool.get_path()
    if not pandoc_path:
        return False

    cmd = [pandoc_path, *args]

    try:
        subprocess.run(cmd, check=True, capture_output=True)
        return True
    except subprocess.CalledProcessError as e:
        if on_log:
            stderr = e.stderr
            if isinstance(stderr, bytes):
                stderr_text = stderr.decode("utf-8", errors="ignore")
            else:
                stderr_text = stderr or ""
            on_log(f"Pandoc Error: {stderr_text}")
        return False
    except Exception as e:
        if on_log:
            on_log(f"Pandoc Execution Error: {e}")
        return False
