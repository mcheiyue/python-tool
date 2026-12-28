import os
from typing import Optional, Union

PathInput = Union[str, os.PathLike[str]]


def normalize_subprocess_path(path: PathInput) -> str:
    """将外部子进程的文件或目录路径规范化为绝对路径，避免以 '-' 开头触发参数注入。"""
    return os.path.abspath(os.fspath(path))


def normalize_optional_subprocess_path(path: Optional[PathInput]) -> Optional[str]:
    """规范化可选的子进程路径参数；为空时返回 None。"""
    if not path:
        return None
    return normalize_subprocess_path(path)
