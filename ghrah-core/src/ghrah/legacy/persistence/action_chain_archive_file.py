"""每 Agent 追加文件与不可变索引，目录发布由调用者持有的 SQL 事务完成。"""

import os
import re
import tempfile
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import file_digest, sha256
from pathlib import Path
from typing import BinaryIO

from ghrah.legacy.persistence.action_chain_archive_format import (
    FRAME_NODES,
    ArchiveScope,
    BlockInfo,
    BlockReader,
    encode_block,
)
from ghrah.legacy.persistence.action_chain_archive_index import (
    MAX_INDEX_ENTRIES,
    IndexReader,
    NodePosition,
    encode_index,
)
from ghrah.legacy.persistence.action_chain_archive_wire import (
    ArchiveError,
    Region,
)
from ghrah.legacy.persistence.action_chain_record import ActionNode
from ghrah.legacy.persistence.file_lock import file_lock

PACK_FILE = "nodes-v2.pack"
MAX_BATCH_BYTES = 64 * 1024 * 1024
_DIGEST = re.compile(r"[a-f0-9]{64}")


@dataclass(frozen=True, slots=True)
class BlockExtent:
    """SQL 目录保存的逻辑块、文件区间和审计摘要。"""

    info: BlockInfo
    offset: int
    length: int
    digest: str
    file_id: str = PACK_FILE


@dataclass(frozen=True, slots=True)
class ArchivePublication:
    """文件同步完成后交给 SQL 的追加范围和索引引用。"""

    agent_id: str
    previous_end: int
    published_end: int
    index_id: str
    blocks: tuple[BlockExtent, ...]


@dataclass(frozen=True, slots=True)
class PreparedArchive:
    """压缩及索引构建完成的单 Agent 批次。"""

    agent_id: str
    blocks: tuple[tuple[BlockInfo, bytes], ...]
    index: bytes


def prepare_archive(
    agent_id: str,
    blocks: Sequence[tuple[ArchiveScope, Sequence[ActionNode]]],
    *,
    frame_nodes: int = FRAME_NODES,
) -> PreparedArchive:
    """预先压缩同一 Agent 的块并生成原 ID 索引。"""
    if not agent_id or not blocks:
        raise ArchiveError("归档批次没有 Agent 或节点")
    encoded, index = [], []
    last_by_branch, sequences = {}, set()
    size = 0
    for scope, nodes in blocks:
        if scope.agent_id != agent_id:
            raise ArchiveError("归档批次不能混用 Agent")
        if len(index) + len(nodes) > MAX_INDEX_ENTRIES:
            raise ArchiveError("归档批次节点数超限")
        data = encode_block(scope, nodes, frame_nodes=frame_nodes)
        for node in nodes:
            if node.sequence in sequences:
                raise ArchiveError("归档批次有重复的全局序号")
            sequences.add(node.sequence)
        first, last = nodes[0], nodes[-1]
        if previous := last_by_branch.get(scope.branch_id):
            if previous.agent_id != scope.agent_id or previous.sequence >= first.sequence:
                raise ArchiveError("同一创建分支的新块必须按原序号顺序追加")
        last_by_branch[scope.branch_id] = last
        size += len(data)
        if size > MAX_BATCH_BYTES:
            raise ArchiveError("归档批次超过字节上限")
        info = BlockInfo(scope, first.sequence, last.sequence, len(nodes), first.parent_node_id)
        encoded.append((info, data))
        index.extend((node.node_id, NodePosition(scope.branch_id, node.sequence)) for node in nodes)
    return PreparedArchive(agent_id, tuple(encoded), encode_index(agent_id, index))


def sync_archive_directory(path: Path) -> None:
    """在支持目录同步的平台持久化归档目录项。"""
    if os.name != "nt":
        handle = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)


def _write_all(stream: BinaryIO, payload: bytes) -> None:
    remaining = memoryview(payload)
    while remaining:
        count = stream.write(remaining)
        if not count:
            raise OSError("归档写入未前进")
        remaining = remaining[count:]


class AgentArchive:
    """私有归档根下按 Agent 隔离的文件入口。"""

    def __init__(self, root: Path, agent_id: str) -> None:
        if not agent_id:
            raise ArchiveError("归档 Agent 不能为空")
        self.agent_id = agent_id
        self.directory = root / sha256(agent_id.encode("utf-8")).hexdigest()

    def index_path(self, index_id: str) -> Path:
        """按内容 ID 构造归档索引文件名。"""
        if not _DIGEST.fullmatch(index_id):
            raise ArchiveError("归档索引文件 ID 无效")
        return self.directory / f"{index_id}.idx"

    @contextmanager
    def writer(self) -> Iterator[ArchiveWriter]:
        """持有 Agent 写锁，调用者需在退出前明确 SQL 发布结果。"""
        self.directory.mkdir(exist_ok=True)
        sync_archive_directory(self.directory.parent)
        with file_lock(self.directory / "archive.lock", blocking=True, nofollow=True):
            writer = ArchiveWriter(self)
            try:
                yield writer
            finally:
                writer._active = False

    @contextmanager
    def open_block(self, extent: BlockExtent, *, published_end: int) -> Iterator[BlockReader]:
        """按调用者的目录快照读取已发布块，保留受限的文件区间。"""
        try:
            if (
                extent.file_id != PACK_FILE
                or extent.info.scope.agent_id != self.agent_id
                or extent.offset < 0
                or extent.length <= 0
                or extent.offset + extent.length > published_end
            ):
                raise ArchiveError("归档块未在本 Agent 的已发布区间内")
            with (self.directory / PACK_FILE).open("rb") as stream:
                if os.fstat(stream.fileno()).st_size < published_end:
                    raise ArchiveError("追加文件短于已发布末尾")
                reader = BlockReader(
                    Region(stream, extent.offset, extent.length),
                    scope=extent.info.scope,
                )
                if reader.info != extent.info:
                    raise ArchiveError("实际归档块与发布目录不符")
                yield reader
        except (ArchiveError, OSError) as exc:
            raise ArchiveError(
                f"{self.agent_id}/{extent.file_id} [{extent.offset},"
                f"{extent.offset + extent.length}) {exc}"
            ) from exc

    @contextmanager
    def open_index(self, index_id: str) -> Iterator[IndexReader]:
        """打开目录已登记的 Agent 索引，使用有界查询校验页。"""
        try:
            with self.index_path(index_id).open("rb") as stream:
                region = Region(stream, 0, os.fstat(stream.fileno()).st_size)
                yield IndexReader(region, agent_id=self.agent_id)
        except (ArchiveError, OSError) as exc:
            raise ArchiveError(f"{self.agent_id}/{index_id}.idx {exc}") from exc

    def read_node(
        self, extent: BlockExtent, position: NodePosition, node_id: str, *, published_end: int
    ) -> ActionNode:
        """使用索引定位并核对块内原 ID、创建分支和序号。"""
        with self.open_block(extent, published_end=published_end) as reader:
            if position.branch_id != reader.info.scope.branch_id:
                raise ArchiveError("归档索引创建分支与数据块不符")
            node = reader.node(position.sequence)
            if node is None or node.node_id != node_id:
                raise ArchiveError("归档索引原 ID 或序号与数据块不符")
            return node


class ArchiveWriter:
    """只能在 Agent 追加锁作用域内恢复和写入文件。"""

    def __init__(self, archive: AgentArchive) -> None:
        self._archive = archive
        self._active = True

    def _require_lock(self) -> None:
        if not self._active:
            raise ArchiveError("归档写锁已释放")

    def _reconcile(self, stream: BinaryIO, published_end: int) -> int:
        size = os.fstat(stream.fileno()).st_size
        if not 0 <= published_end <= size:
            raise ArchiveError(
                f"{self._archive.agent_id}/{PACK_FILE} "
                f"实际长度 {size} 小于已发布末尾 {published_end}，或目录末尾无效"
            )
        if size > published_end:
            stream.truncate(published_end)
            os.fsync(stream.fileno())
        stream.seek(published_end)
        return size - published_end

    def recover(
        self, published_end: int, *, published_indexes: Collection[str] | None = None
    ) -> int:
        """恢复到 SQL 末尾，可清理从未发布且无读者的索引。"""
        self._require_lock()
        path = self._archive.directory / PACK_FILE
        try:
            with path.open("r+b", buffering=0) as stream:
                removed = self._reconcile(stream, published_end)
        except FileNotFoundError as exc:
            if published_end != 0:
                raise ArchiveError(f"{self._archive.agent_id}/{PACK_FILE} 已发布文件缺失") from exc
            removed = 0
        if published_indexes is not None:
            self._remove_unpublished_indexes(published_indexes)
        return removed

    def _remove_unpublished_indexes(self, published_indexes: Collection[str]) -> None:
        for index_id in published_indexes:
            if not self._archive.index_path(index_id).is_file():
                raise ArchiveError(f"{self._archive.agent_id}/{index_id}.idx 已发布文件缺失")
        changed = False
        for file in self._archive.directory.iterdir():
            if (
                file.name.startswith(".index-")
                and file.suffix == ".tmp"
                or file.suffix == ".idx"
                and _DIGEST.fullmatch(file.stem)
                and file.stem not in published_indexes
            ):
                file.unlink()
                changed = True
        if changed:
            sync_archive_directory(self._archive.directory)

    def append(self, published_end: int, prepared: PreparedArchive) -> ArchivePublication:
        """追加并同步已准备的批次，返回尚待 SQL 发布的文件引用。"""
        self._require_lock()
        if prepared.agent_id != self._archive.agent_id:
            raise ArchiveError("归档批次 Agent 与文件所有者不符")
        path = self._archive.directory / PACK_FILE
        if published_end == 0 and not path.exists():
            path.touch(exist_ok=False, mode=0o600)
        offset, extents = published_end, []
        try:
            with path.open("r+b", buffering=0) as stream:
                self._reconcile(stream, published_end)
                for block, data in prepared.blocks:
                    _write_all(stream, data)
                    extents.append(BlockExtent(block, offset, len(data), sha256(data).hexdigest()))
                    offset += len(data)
                os.fsync(stream.fileno())
        except FileNotFoundError as exc:
            raise ArchiveError(f"{self._archive.agent_id}/{PACK_FILE} 已发布文件缺失") from exc
        index_id = self.install_index(prepared.index)
        return ArchivePublication(
            prepared.agent_id, published_end, offset, index_id, tuple(extents)
        )

    def install_index(self, data: bytes) -> str:
        """同步独立索引，交由调用方在 SQL 中发布。"""
        self._require_lock()
        index_id = self._write_index(data)
        sync_archive_directory(self._archive.directory)
        return index_id

    def _write_index(self, data: bytes) -> str:
        index_id = sha256(data).hexdigest()
        target = self._archive.index_path(index_id)
        if target.exists():
            with target.open("rb") as stream:
                if (
                    os.fstat(stream.fileno()).st_size != len(data)
                    or file_digest(stream, "sha256").hexdigest() != index_id
                ):
                    raise ArchiveError(f"{self._archive.agent_id}/{index_id}.idx 内容摘要不符")
            return index_id
        with tempfile.NamedTemporaryFile(
            dir=self._archive.directory, prefix=".index-", suffix=".tmp", delete=False
        ) as stream:
            temporary = Path(stream.name)
            try:
                _write_all(stream, data)
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
        return index_id
