"""按完整 Node ID 查找创建分支和序号的 v1 归档索引。"""

from bisect import bisect_left
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from hashlib import sha256
from struct import Struct

from ghrah.legacy.persistence.action_chain_archive_wire import (
    MAX_SEQUENCE,
    ArchiveError,
    Decoder,
    Region,
    header,
    read_directory,
    text,
)

PAGE_ENTRIES = 128
MAX_INDEX_ENTRIES = 65536
MAX_INDEX_BYTES = 32 * 1024 * 1024
_MAX_PAGE_BYTES = 1024 * 1024
_MAGIC = b"GHACIDX\0"
_COUNTS = Struct("<II")
_PAGE = Struct("<IIH32s")
_SEQUENCE = Struct("<Q")


@dataclass(frozen=True, slots=True)
class NodePosition:
    """Agent 内由原 Node ID 定位的创建分支和序号。"""

    branch_id: str
    sequence: int


@dataclass(frozen=True, slots=True)
class _Page:
    offset: int
    length: int
    count: int
    digest: bytes
    first: bytes
    last: bytes


def encode_index(
    agent_id: str, entries: Iterable[tuple[str, NodePosition]], *, page_entries: int = PAGE_ENTRIES
) -> bytes:
    """生成按原 UTF-8 ID 排序并逐页校验的 Agent 索引。"""
    if not agent_id or not 1 <= page_entries <= PAGE_ENTRIES:
        raise ArchiveError("归档索引作用域或页大小无效")
    rows, size = [], 0
    for node_id, position in entries:
        if not node_id or not position.branch_id or not 0 < position.sequence <= MAX_SEQUENCE:
            raise ArchiveError("归档索引条目无效")
        if len(rows) == MAX_INDEX_ENTRIES:
            raise ArchiveError("归档索引条目数超限")
        encoded_id = text(node_id)
        encoded = encoded_id + text(position.branch_id) + _SEQUENCE.pack(position.sequence)
        size += len(encoded)
        if size > MAX_INDEX_BYTES:
            raise ArchiveError("归档索引超过字节上限")
        rows.append((encoded_id[4:], encoded))
    if not rows:
        raise ArchiveError("归档索引没有条目")
    rows.sort(key=lambda row: row[0])
    if any(left[0] == right[0] for left, right in zip(rows, rows[1:])):
        raise ArchiveError("归档索引包含重复节点 ID")
    offset, pages, payloads = 0, [], []
    for start in range(0, len(rows), page_entries):
        page = rows[start : start + page_entries]
        payload = b"".join(row[1] for row in page)
        if len(payload) > _MAX_PAGE_BYTES or offset + len(payload) > MAX_INDEX_BYTES:
            raise ArchiveError("归档索引文件或页超过字节上限")
        pages.append(
            _PAGE.pack(offset, len(payload), len(page), sha256(payload).digest())
            + text(page[0][0].decode("utf-8"))
            + text(page[-1][0].decode("utf-8"))
        )
        payloads.append(payload)
        offset += len(payload)
    prefix = header(_MAGIC, text(agent_id) + _COUNTS.pack(len(rows), len(pages)) + b"".join(pages))
    if len(prefix) + offset > MAX_INDEX_BYTES:
        raise ArchiveError("归档索引超过字节上限")
    return prefix + b"".join(payloads)


class IndexReader:
    """从已发布的索引文件定位最多一页。"""

    def __init__(self, region: Region, *, agent_id: str) -> None:
        if not 0 < region.length <= MAX_INDEX_BYTES:
            raise ArchiveError("归档索引文件长度无效")
        directory, self._data_start, _ = read_directory(region, _MAGIC)
        if not agent_id or directory.text() != agent_id:
            raise ArchiveError("归档索引 Agent 不符")
        count, page_count = directory.unpack(_COUNTS)
        if not 1 <= page_count <= count <= MAX_INDEX_ENTRIES:
            raise ArchiveError("归档索引计数无效")
        pages = []
        end, total, previous = 0, 0, b""
        for _ in range(page_count):
            first_page = directory.unpack(_PAGE)
            first, last = directory.text().encode("utf-8"), directory.text().encode("utf-8")
            page = _Page(*first_page, first, last)
            if (
                not previous < first <= last
                or not 1 <= page.count <= PAGE_ENTRIES
                or page.offset != end
                or not 0 < page.length <= _MAX_PAGE_BYTES
            ):
                raise ArchiveError("归档索引页目录范围不一致")
            pages.append(page)
            end += page.length
            total += page.count
            previous = last
        directory.finish()
        if self._data_start + end != region.length or total != count:
            raise ArchiveError("归档索引与页目录不一致")
        self._region = region
        self._pages = tuple(pages)
        self._last = tuple(page.last for page in pages)

    def find(self, node_id: str) -> NodePosition | None:
        """精确匹配完整 ID，返回原创建分支和序号。"""
        key = text(node_id)[4:]
        index = bisect_left(self._last, key)
        if index == len(self._pages) or key < self._pages[index].first:
            return None
        return next(
            (
                position
                for current, position in self._entries(self._pages[index])
                if current == node_id
            ),
            None,
        )

    def entries(self) -> Iterator[tuple[str, NodePosition]]:
        """按原 ID 顺序读取并校验每一页。"""
        for page in self._pages:
            yield from self._entries(page)

    def _entries(self, page: _Page) -> list[tuple[str, NodePosition]]:
        payload = self._region.read(self._data_start + page.offset, page.length)
        if sha256(payload).digest() != page.digest:
            raise ArchiveError("归档索引页校验失败")
        decoder = Decoder(payload)
        previous = b""
        entries = []
        for position in range(page.count):
            node_id = decoder.text()
            current = node_id.encode("utf-8")
            branch_id = decoder.text()
            (sequence,) = decoder.unpack(_SEQUENCE)
            if not previous < current or not branch_id or not 0 < sequence <= MAX_SEQUENCE:
                raise ArchiveError("归档索引页条目无效")
            if position == 0 and current != page.first:
                raise ArchiveError("归档索引页起点不符")
            entries.append((node_id, NodePosition(branch_id, sequence)))
            previous = current
        decoder.finish()
        if previous != page.last:
            raise ArchiveError("归档索引页末尾不符")
        return entries
