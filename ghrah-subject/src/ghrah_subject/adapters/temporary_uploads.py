"""上传使用自动删除的二进制临时文件，不在主库保存进行中的流。"""

from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryFile
from typing import BinaryIO

from ..entity.common import StorageError


@dataclass(frozen=True, slots=True)
class TemporaryUpload:
    stream: BinaryIO

    @classmethod
    def open(cls, directory: Path) -> TemporaryUpload:
        """只在开始上传时创建临时流。"""
        try:
            return cls(TemporaryFile(dir=directory))
        except OSError as exc:
            raise StorageError("创建附件临时文件失败") from exc

    def append(self, block: bytes) -> None:
        """部分写入不可安全续传。"""
        try:
            if self.stream.write(block) != len(block):
                raise StorageError("附件分块写入不完整")
        except OSError as exc:
            raise StorageError("写入附件临时文件失败") from exc

    def content(self, size: int) -> bytes:
        """提交前校验实际长度，避免发布截断或额外的字节。"""
        try:
            self.stream.seek(0)
            data = self.stream.read(size + 1)
        except OSError as exc:
            raise StorageError("读取附件临时文件失败") from exc
        if len(data) != size:
            raise StorageError("附件临时文件长度不符")
        return data

    def close(self) -> None:
        """关闭时的缓冲错误不能覆盖原提交结果。"""
        with suppress(OSError):
            self.stream.close()
