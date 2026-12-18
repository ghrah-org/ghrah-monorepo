"""从发行版路径读取指定执行器能力定义原文。"""

from pathlib import Path


class FileDefinitionReader:
    """定义文件读取端口适配器；保留原始文件系统异常供上层失败。"""

    def read_bytes(self, path: str) -> bytes:
        """读取给定路径的定义原文。"""
        return Path(path).read_bytes()
