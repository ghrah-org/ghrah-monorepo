"""ActionChain 归档的受限二进制区间和校验。"""

from dataclasses import dataclass
from hashlib import sha256
from struct import Struct
from typing import BinaryIO

VERSION = 1
BLOCK_VERSION = 3
MAX_SEQUENCE = 2**63 - 1
MAX_DIRECTORY = 1024 * 1024
MAX_TEXT = 64 * 1024
_NULL = 2**32 - 1
HEADER = Struct("<8sHI32s")
_LENGTH = Struct("<I")


class ArchiveError(ValueError):
    """归档格式、作用域或文件完整性无效。"""


@dataclass(frozen=True, slots=True)
class Region:
    """调用者从已发布目录取得的只读文件区间。"""

    stream: BinaryIO
    offset: int
    length: int

    def read(self, offset: int, length: int) -> bytes:
        """精确读取本区间内的字节，短文件按损坏处理。"""
        if self.offset < 0 or offset < 0 or length < 0 or offset + length > self.length:
            raise ArchiveError("归档读取超出文件区间")
        self.stream.seek(self.offset + offset)
        result = self.stream.read(length)
        if len(result) != length:
            raise ArchiveError("归档文件短于已登记区间")
        return result


class Decoder:
    """从已核对大小和校验值的内存区间逐字段解码。"""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._offset = 0

    def take(self, count: int) -> bytes:
        """读取指定长度的字段。"""
        end = self._offset + count
        if end > len(self._data):
            raise ArchiveError("归档字段不完整")
        value = self._data[self._offset : end]
        self._offset = end
        return value

    def unpack(self, layout: Struct) -> tuple:
        """读取定长小端格式。"""
        return layout.unpack(self.take(layout.size))

    def text(self, *, nullable: bool = False) -> str | None:
        """读取 UTF-8 字段，空值与空字符串分别编码。"""
        (length,) = self.unpack(_LENGTH)
        if length == _NULL and nullable:
            return None
        if length > MAX_TEXT:
            raise ArchiveError("归档文本长度超限")
        try:
            return self.take(length).decode("utf-8")
        except UnicodeError as exc:
            raise ArchiveError("归档文本编码无效") from exc

    def finish(self) -> None:
        """确认整个目录或记录已按格式消费。"""
        if self._offset != len(self._data):
            raise ArchiveError("归档区间包含未解释的字节")


def text(value: str | None) -> bytes:
    """编码 UTF-8 字段和空值。"""
    if value is None:
        return _LENGTH.pack(_NULL)
    try:
        data = value.encode("utf-8")
    except UnicodeError as exc:
        raise ArchiveError("归档文本编码无效") from exc
    if len(data) > MAX_TEXT:
        raise ArchiveError("归档文本长度超限")
    return _LENGTH.pack(len(data)) + data


def header(magic: bytes, directory: bytes, *, version: int = VERSION) -> bytes:
    """编码版本、目录长度及 SHA-256。"""
    if len(directory) > MAX_DIRECTORY:
        raise ArchiveError("归档目录长度超限")
    return HEADER.pack(magic, version, len(directory), sha256(directory).digest()) + directory


def read_directory(
    region: Region, magic: bytes, *, versions: tuple[int, ...] = (VERSION,)
) -> tuple[Decoder, int, int]:
    """验证容器头并返回目录、数据区起点和格式版本。"""
    kind, version, length, digest = HEADER.unpack(region.read(0, HEADER.size))
    if kind != magic or version not in versions:
        raise ArchiveError("归档文件类型或版本不受支持")
    if length > MAX_DIRECTORY:
        raise ArchiveError("归档目录长度超限")
    directory = region.read(HEADER.size, length)
    if sha256(directory).digest() != digest:
        raise ArchiveError("归档目录校验失败")
    return Decoder(directory), HEADER.size + length, version
