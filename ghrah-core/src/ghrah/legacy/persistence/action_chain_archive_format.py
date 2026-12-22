"""ActionChain 归档节点块与独立 Zstandard 帧。"""

from bisect import bisect_left
from collections.abc import Iterator, Sequence
from compression import zstd
from dataclasses import dataclass
from hashlib import sha256
from struct import Struct

from .action_chain_archive_wire import (
    BLOCK_VERSION,
    MAX_SEQUENCE,
    ArchiveError,
    Decoder,
    Region,
    header,
    read_directory,
    text,
)
from .action_chain_record import ActionNode

BLOCK_NODES = 512
FRAME_NODES = 64
MAX_BLOCK_BYTES = 32 * 1024 * 1024
MAX_FRAME_BYTES = 2 * 1024 * 1024
MAX_DECODED_FRAME = 2 * 1024 * 1024
MAX_RECORD_BYTES = 256 * 1024
_MAGIC = b"GHACBLK\0"
_BLOCK = Struct("<QQHH")
_FRAME = Struct("<QQHIII32s")
_RECORD = Struct("<IQQ")


@dataclass(frozen=True, slots=True)
class ArchiveScope:
    """节点的 Agent 与创建分支。"""

    agent_id: str
    branch_id: str

    def encode(self) -> bytes:
        """用 Agent 和创建分支编码已核定的作用域。"""
        if not all((self.agent_id, self.branch_id)):
            raise ArchiveError("归档作用域不完整")
        return text(self.agent_id) + text(self.branch_id)


@dataclass(frozen=True, slots=True)
class BlockInfo:
    """可发布块的逻辑范围。"""

    scope: ArchiveScope
    first: int
    last: int
    count: int
    parent_node_id: str | None


@dataclass(frozen=True, slots=True)
class _Frame:
    first: int
    last: int
    count: int
    offset: int
    size: int
    decoded_size: int
    digest: bytes
    parent_node_id: str | None
    last_node_id: str


def _valid_node(node: ActionNode, scope: ArchiveScope) -> bool:
    return (
        (node.agent_id, node.branch_id) == (scope.agent_id, scope.branch_id)
        and bool(node.node_id and node.event_id and node.recorded_at)
        and node.kind
        in (
            "root",
            "message_adopted",
            "model_replied",
            "tool_returned",
            "reply_adopted",
            "configuration_changed",
            "summary_adopted",
        )
        and (node.parent_node_id is None) == (node.kind == "root")
        and (node.parent_node_id is None or bool(node.parent_node_id))
        and node.node_id != node.parent_node_id
        and 0 < node.sequence <= MAX_SEQUENCE
        and 0 <= node.execution_generation <= MAX_SEQUENCE
    )


def _check_nodes(scope: ArchiveScope, nodes: Sequence[ActionNode], parent: str | None) -> None:
    previous = 0
    seen = set()
    for node in nodes:
        if not _valid_node(node, scope):
            raise ArchiveError("归档节点字段或创建分支不符")
        if node.sequence <= previous or node.parent_node_id != parent or node.node_id in seen:
            raise ArchiveError("归档节点序号、父边或 ID 不一致")
        previous, parent = node.sequence, node.node_id
        seen.add(node.node_id)


def _encode_node(node: ActionNode) -> bytes:
    fields = b"".join(
        text(value)
        for value in (
            node.node_id,
            node.kind,
            node.recorded_at,
            node.parent_node_id,
            node.turn_id,
            node.instance_id,
            node.call_id,
            node.tool_name,
            node.error_code,
            node.event_id,
        )
    )
    if len(fields) > MAX_RECORD_BYTES:
        raise ArchiveError("归档节点超过字节上限")
    return _RECORD.pack(len(fields), node.sequence, node.execution_generation) + fields


def _raw_frames(
    nodes: Sequence[ActionNode], frame_nodes: int
) -> Iterator[tuple[Sequence[ActionNode], bytearray]]:
    start = 0
    raw = bytearray()
    for index, node in enumerate(nodes):
        encoded = _encode_node(node)
        if len(encoded) > MAX_DECODED_FRAME:
            raise ArchiveError("归档节点超过帧的解压字节上限")
        if index - start == frame_nodes or len(raw) + len(encoded) > MAX_DECODED_FRAME:
            yield nodes[start:index], raw
            start, raw = index, bytearray()
        raw.extend(encoded)
    yield nodes[start:], raw


def encode_block(
    scope: ArchiveScope, nodes: Sequence[ActionNode], *, frame_nodes: int = FRAME_NODES
) -> bytes:
    """将一条创建分支的连续父链编码成可按帧读取的块。"""
    if not 1 <= len(nodes) <= BLOCK_NODES or not 1 <= frame_nodes <= FRAME_NODES:
        raise ArchiveError("归档块或帧的节点数无效")
    scope_bytes = scope.encode()
    parent = nodes[0].parent_node_id
    _check_nodes(scope, nodes, parent)
    frames, payloads = [], []
    offset = 0
    for batch, raw in _raw_frames(nodes, frame_nodes):
        encoded = zstd.compress(raw, level=3)
        if len(encoded) > MAX_FRAME_BYTES or offset + len(encoded) > MAX_BLOCK_BYTES:
            raise ArchiveError("归档块或帧超过压缩字节上限")
        frames.append(
            _FRAME.pack(
                batch[0].sequence,
                batch[-1].sequence,
                len(batch),
                offset,
                len(encoded),
                len(raw),
                sha256(encoded).digest(),
            )
            + text(batch[0].parent_node_id)
            + text(batch[-1].node_id)
        )
        payloads.append(encoded)
        offset += len(encoded)
    directory = (
        scope_bytes
        + _BLOCK.pack(nodes[0].sequence, nodes[-1].sequence, len(nodes), len(frames))
        + text(parent)
        + b"".join(frames)
    )
    prefix = header(_MAGIC, directory, version=BLOCK_VERSION)
    if len(prefix) + offset > MAX_BLOCK_BYTES:
        raise ArchiveError("归档块超过字节上限")
    return prefix + b"".join(payloads)


def _decode_node(fields: Decoder, scope: ArchiveScope) -> ActionNode:
    length, sequence, generation = fields.unpack(_RECORD)
    if length > MAX_RECORD_BYTES:
        raise ArchiveError("归档节点超过字节上限")
    node = Decoder(fields.take(length))
    node_id, kind, recorded_at = node.text(), node.text(), node.text()
    parent, turn, instance, call, tool, error = (node.text(nullable=True) for _ in range(6))
    event_id = node.text()
    node.finish()
    return ActionNode(
        sequence,
        node_id,
        scope.agent_id,
        scope.branch_id,
        parent,
        turn,
        instance,
        kind,
        recorded_at,
        call,
        tool,
        error,
        generation,
        event_id,
    )


class BlockReader:
    """打开有界归档块，按序号只解压需要的帧。"""

    def __init__(self, region: Region, *, scope: ArchiveScope) -> None:
        if not 0 < region.length <= MAX_BLOCK_BYTES:
            raise ArchiveError("归档块长度无效")
        directory, self._data_start, _ = read_directory(region, _MAGIC, versions=(BLOCK_VERSION,))
        agent_id = directory.text()
        branch_id = directory.text()
        if not all((agent_id, branch_id)) or (agent_id, branch_id) != (
            scope.agent_id,
            scope.branch_id,
        ):
            raise ArchiveError("归档块作用域不符")
        first, last, count, frame_count = directory.unpack(_BLOCK)
        parent_node_id = directory.text(nullable=True)
        if not 1 <= frame_count <= count <= BLOCK_NODES or not 0 < first <= last <= MAX_SEQUENCE:
            raise ArchiveError("归档块范围或计数无效")
        frames = []
        end, previous, total, parent = 0, 0, 0, parent_node_id
        for _ in range(frame_count):
            frame = _Frame(
                *directory.unpack(_FRAME), directory.text(nullable=True), directory.text()
            )
            if (
                not previous < frame.first <= frame.last <= MAX_SEQUENCE
                or not 1 <= frame.count <= min(FRAME_NODES, frame.last - frame.first + 1)
                or frame.offset != end
                or not 0 < frame.size <= MAX_FRAME_BYTES
                or not 0 < frame.decoded_size <= MAX_DECODED_FRAME
                or frame.parent_node_id != parent
                or not frame.last_node_id
            ):
                raise ArchiveError("归档帧目录范围不一致")
            frames.append(frame)
            end += frame.size
            previous, parent = frame.last, frame.last_node_id
            total += frame.count
        directory.finish()
        if (
            self._data_start + end != region.length
            or first != frames[0].first
            or last != frames[-1].last
            or count != total
        ):
            raise ArchiveError("归档块与帧目录不一致")
        self.info = BlockInfo(scope, first, last, count, parent_node_id)
        self._region = region
        self._frames = tuple(frames)
        self._last = tuple(frame.last for frame in frames)

    def _read_frame(self, frame: _Frame) -> tuple[ActionNode, ...]:
        data = self._region.read(self._data_start + frame.offset, frame.size)
        if sha256(data).digest() != frame.digest:
            raise ArchiveError("归档帧校验失败")
        decoder = zstd.ZstdDecompressor(options={zstd.DecompressionParameter.window_log_max: 21})
        try:
            raw = decoder.decompress(data, max_length=frame.decoded_size + 1)
        except zstd.ZstdError as exc:
            raise ArchiveError("归档帧无法解压") from exc
        if len(raw) != frame.decoded_size or not decoder.eof or decoder.unused_data:
            raise ArchiveError("归档帧实际解压长度不符")
        reader = Decoder(raw)
        nodes = tuple(_decode_node(reader, self.info.scope) for _ in range(frame.count))
        reader.finish()
        _check_nodes(self.info.scope, nodes, frame.parent_node_id)
        if (nodes[0].sequence, nodes[-1].sequence, nodes[-1].node_id) != (
            frame.first,
            frame.last,
            frame.last_node_id,
        ):
            raise ArchiveError("归档帧实际节点范围不符")
        return nodes

    def node(self, sequence: int) -> ActionNode | None:
        """使用原序号定位单帧，允许序号空洞。"""
        index = bisect_left(self._last, sequence)
        if index == len(self._frames) or sequence < self._frames[index].first:
            return None
        return next(
            (node for node in self._read_frame(self._frames[index]) if node.sequence == sequence),
            None,
        )

    def history(
        self, *, before: int | None = None, limit: int = BLOCK_NODES
    ) -> tuple[ActionNode, ...]:
        """沿块内父链倒序读取早于原序号游标的一页。"""
        if not 1 <= limit <= BLOCK_NODES:
            raise ArchiveError("归档历史页大小无效")
        results = []
        for frame in reversed(self._frames):
            if before is not None and frame.first >= before:
                continue
            for node in reversed(self._read_frame(frame)):
                if before is None or node.sequence < before:
                    results.append(node)
                    if len(results) == limit:
                        return tuple(results)
        return tuple(results)
