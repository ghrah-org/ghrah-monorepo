import errno
import json
import os
import sqlite3
from base64 import b64decode
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from io import BytesIO
from multiprocessing import get_context
from pathlib import Path

import pytest
from archive_catalog_fixture import ArchiveCatalog
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.agents.action_chain import ActionBranch, ActionNode
from ghrah.agents.branch_compaction_queue import BranchCompactionLease
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.execution_policy import SlotLimits
from ghrah.agents.model_usage import MeteredReply, TokenUsage
from ghrah.agents.turn_state import ExecutionCheckpoint, ToolCall, ToolResult
from ghrah.communication.records import BranchTarget, TurnControlCommand, TurnRecord
from ghrah.communication.submission import Submission
from ghrah.core import Core, open_core
from ghrah.errors import CoreError
from ghrah.persistence import action_chain_archive_file as archive_files
from ghrah.persistence.action_chain_archive_file import PACK_FILE, AgentArchive, ArchiveWriter
from ghrah.persistence.action_chain_archive_format import ArchiveScope, BlockReader, encode_block
from ghrah.persistence.action_chain_archive_index import IndexReader, NodePosition, encode_index
from ghrah.persistence.action_chain_archive_wire import ArchiveError, Region
from ghrah.persistence.schema import SCHEMA_VERSION

ECHO = ToolRef("archive-test", "1.0.0", "echo")
CONVERSATION = ToolRef("ghrah.core", "0.1.0", "conversation")


@dataclass
class HotHistory:
    database: Path
    agent: str
    other: str
    session: str
    main: str
    fork: str
    nested: str
    paused: TurnRecord
    paths: dict[tuple[str, str, str], tuple[ActionBranch, tuple[ActionNode, ...]]]
    nodes: dict[tuple[str, str, str], list[ActionNode]]


async def _echo(_run, arguments):
    return arguments["text"]


class EchoModel:
    supports_conversation = True

    async def step(self, inputs, tools):
        assert [tool.name for tool in tools] == ["echo"]
        if isinstance(inputs[-1], ToolResult):
            assert inputs[-1] == ToolResult("echo-call", "回执")
            return "工具完成"
        return ToolCall("echo-call", "echo", {"text": "回执"})


class SummaryModel:
    async def step(self, inputs, tools):
        assert not tools and json.loads(inputs[1].text)["turns"]
        return MeteredReply("summary", "local", "fixture", "测试摘要", None, TokenUsage(30, 4))


def _send(core: Core, agent: str, branch: str, key: str) -> TurnRecord:
    return core.messages.accept_external_many(
        "viewer", (BranchTarget(agent, branch),), Submission(key.encode().hex(), key * 30)
    ).turns[0]


def _control(turn: TurnRecord, request_id: str) -> TurnControlCommand:
    delivery = turn.delivery
    return TurnControlCommand(
        delivery.branch_id,
        turn.turn_id,
        delivery.delivery_id,
        delivery.execution_generation,
        request_id,
        delivery.instance_id,
    )


def _read_hot(database: Path) -> dict[tuple[str, str, str], list[ActionNode]]:
    grouped = defaultdict(list)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        for row in db.execute("""
            SELECT s.agent_id, n.* FROM action_chain_nodes n
            JOIN sessions s USING (session_id) ORDER BY n.sequence
        """):
            fields = dict(row)
            agent = fields.pop("agent_id")
            node = ActionNode(**fields)
            grouped[agent, node.session_id, node.branch_id].append(node)
    return dict(grouped)


@pytest.fixture
async def hot_history(tmp_path):
    database = tmp_path / "core.sqlite3"
    paths = {}
    with (
        open_core(database, templates=(AgentTemplate("test"),), tools={ECHO: _echo}) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("甲", "test").agent_id
        other = core.agents.create("乙", "test").agent_id
        core.abilities.catalog.install(
            AbilityPackage(ECHO.package, ECHO.version, (ToolSpec("echo", "回执"),))
        )
        core.abilities.grant(agent, ECHO)
        core.abilities.bind(agent, "echo", ECHO)
        core.abilities.grant(agent, CONVERSATION)
        contexts = {}
        for owner, name in ((agent, "主"), (agent, "副"), (other, "外部")):
            item, _ = core.contexts.create(owner, name, name.encode().hex())
            (branch,) = core.action_chains.branches(owner, item["session_id"])
            contexts[name] = branch
        main = contexts["主"]
        run = core.agents.attach_run(agent, "run-a")
        peer = core.agents.attach_run(other, "run-b")
        first = _send(core, agent, main.branch_id, "工具")
        assert (await core.run_next(run, EchoModel())).reply.text == "工具完成"
        first_end = core.action_chains.history(agent, main.session_id, main.branch_id)[0]
        assert first_end.node_id == f"end-{first.delivery.delivery_id}"
        fork, _ = core.contexts.fork(
            agent, main.session_id, main.branch_id, first_end.node_id, "派生", "fork"
        )
        for index in range(6):
            for owner, branch, actor in ((agent, main, run), (other, contexts["外部"], peer)):
                _send(core, owner, branch.branch_id, f"{owner}-{index}")
                core.messages.complete(core.messages.claim(actor), "回复" * 40)
        _send(core, agent, contexts["副"].branch_id, "第二会话")
        core.messages.complete(core.messages.claim(run), "副会话回复")
        (current,) = [
            b for b in core.action_chains.branches(agent, main.session_id) if b.name == "main"
        ]
        core.branch_compactions.submit(
            agent, main.session_id, main.branch_id, current.head_node_id, "compaction"
        )
        job = core.claim_work(run, SlotLimits())
        assert isinstance(job, BranchCompactionLease)
        await core.branch_compactions.compact(job, SummaryModel())
        assert core.branch_compactions.status(agent, main.session_id, main.branch_id)["summary"]
        _send(core, agent, main.branch_id, "压缩后")
        claim = core.messages.claim(run)
        assert "测试摘要" in core.messages.context(claim)[0].text
        core.messages.complete(claim, "压缩后回复")
        snapshot = core.contexts.configuration(agent, main.session_id, fork["branch_id"])
        changed, _ = core.contexts.configure(
            agent,
            main.session_id,
            fork["branch_id"],
            snapshot["head_node_id"],
            {**snapshot["configuration"], "system_prompt": "派生提示"},
            "change-config",
        )
        nested, _ = core.contexts.fork(
            agent, main.session_id, fork["branch_id"], changed["head_node_id"], "再派生", "nested"
        )
        _send(core, agent, nested["branch_id"], "留待恢复")
        claim = core.messages.claim(run)
        assert claim.configuration.configuration.system_prompt == "派生提示"
        core.messages.controls.request(agent, _control(claim.turn, "pause"), "hard")
        paused = core.messages.controls.suspend(
            claim,
            core.action_chains.head(claim.turn),
            ExecutionCheckpoint([claim.turn.message.prompt()]),
        )
        assert paused.delivery.state == "paused"
        for owner in (agent, other):
            for session in core.agents.sessions(owner):
                for branch in core.action_chains.branches(owner, session.session_id):
                    args = (owner, session.session_id, branch.branch_id)
                    paths[args] = branch, core.action_chains.history(*args, limit=100)
    return HotHistory(
        database,
        agent,
        other,
        main.session_id,
        main.branch_id,
        fork["branch_id"],
        nested["branch_id"],
        paused,
        paths,
        _read_hot(database),
    )


def test_real_hot_paths_and_resume(hot_history):
    baseline = hot_history
    by_id = {node.node_id: node for nodes in baseline.nodes.values() for node in nodes}
    assert {"configuration_changed", "summary_adopted", "tool_returned"} <= {
        node.kind for node in by_id.values()
    }
    with open_core(baseline.database) as core:
        for scope, (branch, expected) in baseline.paths.items():
            first = core.action_chains.history(*scope, limit=2)
            assert (
                first + core.action_chains.history(*scope, before=first[-1].sequence, limit=100)
                == expected
            )
            for index, row in enumerate(expected):
                assert core.action_chains.node(*scope[:2], row.node_id) == by_id[row.node_id] == row
                assert row.parent_node_id == (
                    expected[index + 1].node_id if index + 1 < len(expected) else None
                )
            assert branch.head_node_id == expected[0].node_id
        with pytest.raises(CoreError, match="会话不存在"):
            core.action_chains.history(baseline.other, baseline.session, baseline.main)
        core.messages.controls.request(
            baseline.agent, _control(baseline.paused, "resume"), "resume"
        )
        run = core.agents.attach_run(baseline.agent, "reopened")
        renewed = core.messages.claim(run)
        assert renewed.turn.turn_id == baseline.paused.turn_id
        assert renewed.turn.delivery.execution_generation == 2
        assert renewed.configuration.configuration.system_prompt == "派生提示"
        assert core.messages.complete(renewed, "续跑完成").reply.text == "续跑完成"


class MeasuredFile(BytesIO):
    def __init__(self, payload: bytes):
        super().__init__(payload)
        self.read_sizes = []

    def read(self, size=-1):
        self.read_sizes.append(size)
        return super().read(size)


def _region(data: bytes) -> Region:
    return Region(BytesIO(data), 0, len(data))


def _main(history: HotHistory):
    scope = (history.agent, history.session, history.main)
    return ArchiveScope(*scope), history.nodes[scope]


def test_block_and_index_preserve_fields_and_read_only_one_frame_or_page(hot_history):
    scope, nodes = _main(hot_history)
    block = encode_block(scope, nodes, frame_nodes=2)
    source = MeasuredFile(block)
    reader = BlockReader(Region(source, 0, len(block)), agent_id=scope.agent_id)
    source.read_sizes.clear()
    assert reader.node(nodes[6].sequence) == nodes[6]
    assert len(source.read_sizes) == 1
    assert reader.history() == tuple(reversed(nodes))
    assert reader.history(before=nodes[4].sequence, limit=3) == tuple(reversed(nodes[1:4]))
    gap = next(a.sequence + 1 for a, b in zip(nodes, nodes[1:]) if a.sequence + 1 < b.sequence)
    assert reader.node(gap) is None
    entries = [(node.node_id, NodePosition(node.branch_id, node.sequence)) for node in nodes]
    data = encode_index(scope.agent_id, reversed(entries), page_entries=2)
    source = MeasuredFile(data)
    index = IndexReader(Region(source, 0, len(data)), agent_id=scope.agent_id)
    source.read_sizes.clear()
    assert index.find(entries[6][0]) == entries[6][1]
    assert len(source.read_sizes) == 1
    assert index.find("no-such-id") is None
    for key, position in entries:
        assert index.find(key) == position
    with pytest.raises(ArchiveError, match="Agent"):
        IndexReader(_region(data), agent_id=hot_history.other)


def test_format_rejects_bad_input_and_damage(hot_history):
    scope, nodes = _main(hot_history)
    block = encode_block(scope, nodes[:4], frame_nodes=2)
    with pytest.raises(ArchiveError, match="作用域"):
        BlockReader(_region(block), agent_id="other")
    for bad in (block[:20], block[:-1], block[:8] + b"\xff\xff" + block[10:]):
        with pytest.raises(ArchiveError):
            BlockReader(_region(bad), agent_id=scope.agent_id)
    directory_damage = bytearray(block)
    directory_damage[50] ^= 1
    with pytest.raises(ArchiveError, match="目录校验"):
        BlockReader(_region(directory_damage), agent_id=scope.agent_id)
    damaged = block[:-1] + bytes([block[-1] ^ 1])
    reader = BlockReader(_region(damaged), agent_id=scope.agent_id)
    assert reader.node(nodes[0].sequence) == nodes[0]
    with pytest.raises(ArchiveError, match="帧校验"):
        reader.node(nodes[3].sequence)
    for changed in (
        replace(nodes[1], branch_id="other"),
        replace(nodes[1], session_id="other"),
        replace(nodes[1], node_id=nodes[0].node_id),
        replace(nodes[1], sequence=nodes[0].sequence),
        replace(nodes[1], parent_node_id="wrong"),
        replace(nodes[1], tool_name="x" * (64 * 1024 + 1)),
    ):
        with pytest.raises(ArchiveError):
            encode_block(scope, [nodes[0], changed])
    entry = (nodes[0].node_id, NodePosition(nodes[0].branch_id, nodes[0].sequence))
    with pytest.raises(ArchiveError, match="重复"):
        encode_index(scope.agent_id, [entry, entry])
    data = encode_index(scope.agent_id, [entry])
    index = IndexReader(_region(data[:-1] + bytes([data[-1] ^ 1])), agent_id=scope.agent_id)
    with pytest.raises(ArchiveError, match="索引页校验"):
        index.find(entry[0])


@pytest.fixture
def catalog(tmp_path, hot_history):
    with closing(ArchiveCatalog(tmp_path / "isolated", create=True)) as catalog:
        for scope, nodes in hot_history.nodes.items():
            catalog.insert(ArchiveScope(*scope), nodes)
        yield catalog


def test_atomic_visibility_and_real_mixed_history(catalog, hot_history):
    baseline = hot_history
    scope, nodes = _main(baseline)
    with closing(ArchiveCatalog(catalog.root)) as old:
        old.db.execute("BEGIN")
        assert old.end(baseline.agent) == 0
        fork_scope = ArchiveScope(baseline.agent, baseline.session, baseline.fork)
        fork_nodes = baseline.nodes[baseline.agent, baseline.session, baseline.fork]
        groups = [(scope, nodes[:3]), (scope, nodes[3:10]), (fork_scope, fork_nodes)]
        receipt = catalog.publish(baseline.agent, "first", groups)
        assert len(receipt.blocks) == 3
        assert catalog.publish(baseline.agent, "first", groups) == receipt
        with pytest.raises(ArchiveError, match="同一批次"):
            catalog.publish(baseline.agent, "first", [(scope, nodes[:2])])
        assert (
            old.db.execute("SELECT COUNT(*) FROM hot").fetchone()[0]
            > catalog.db.execute("SELECT COUNT(*) FROM hot").fetchone()[0]
        )
        assert old.node(baseline.agent, nodes[0].node_id) == nodes[0]
        assert catalog.node(baseline.other, nodes[0].node_id) is None
        assert catalog.node(baseline.agent, nodes[0].node_id, session="other") is None
        for (agent, session, _), (branch, history) in baseline.paths.items():
            first = catalog.history(agent, session, branch.head_node_id, limit=4)
            older = catalog.history(
                agent, session, branch.head_node_id, before=first[-1].sequence, limit=100
            )
            assert first + older == history
    pack = AgentArchive(catalog.files, baseline.agent).directory / PACK_FILE
    size = pack.stat().st_size
    with pytest.raises(ArchiveError, match="重叠"):
        catalog.publish(baseline.agent, "overlap", [(scope, nodes[9:12])])
    assert pack.stat().st_size > size
    assert catalog.recover(baseline.agent) > 0
    assert pack.stat().st_size == size


def _crash_writer(root, agent, key, groups, phase):
    def crash(point):
        if point == phase:
            os._exit(86)

    if phase == "partial":

        def partial(stream, payload):
            stream.write(payload[: len(payload) // 2])
            os.fsync(stream.fileno())
            crash("partial")

        archive_files._write_all = partial
    if phase == "data_durable":

        def index_not_written(*_args):
            crash("data_durable")

        ArchiveWriter._write_index = index_not_written
    with closing(ArchiveCatalog(root)) as catalog:
        catalog.publish(agent, key, groups, boundary=crash)


@pytest.mark.parametrize(
    "phase", ["partial", "data_durable", "files_durable", "before_commit", "after_commit"]
)
def test_published_prefix_survives_process_exit(catalog, hot_history, phase):
    scope, nodes = _main(hot_history)
    agent = scope.agent_id
    first = catalog.publish(agent, "existing", [(scope, nodes[:4])])
    archive = AgentArchive(catalog.files, agent)
    pack = archive.directory / PACK_FILE
    existing = pack.read_bytes()
    groups = [(scope, nodes[4:9])]
    other = hot_history.other
    other_scope, other_nodes = next(
        (ArchiveScope(*scope), rows)
        for scope, rows in hot_history.nodes.items()
        if scope[0] == other
    )
    other_pack = AgentArchive(catalog.files, other).directory / PACK_FILE
    catalog.publish(other, "neighbor", [(other_scope, other_nodes[:3])])
    other_bytes = other_pack.read_bytes()
    context = get_context("spawn")
    child = context.Process(
        target=_crash_writer, args=(catalog.root, agent, "crash", groups, phase)
    )
    child.start()
    child.join(15)
    if child.is_alive():
        child.kill()
        child.join()
    assert child.exitcode == 86
    with closing(ArchiveCatalog(catalog.root)) as reopened:
        committed = phase == "after_commit"
        assert (reopened.end(agent) > first.published_end) == committed
        reopened.publish(other, "neighbor-continued", [(other_scope, other_nodes[3:5])])
        assert (reopened.recover(agent) == 0) == committed
        assert pack.read_bytes().startswith(existing)
        assert other_pack.read_bytes().startswith(other_bytes)
        assert reopened.node(other, other_nodes[0].node_id) == other_nodes[0]
        assert reopened.node(other, other_nodes[4].node_id) == other_nodes[4]
        result = reopened.publish(agent, "crash", groups)
        assert result == reopened.publish(agent, "crash", groups)
        assert result.previous_end == len(existing)
        assert reopened.end(agent) == pack.stat().st_size
        assert {path.stem for path in archive.directory.glob("*.idx")} == {
            first.index_id,
            result.index_id,
        }
        for node in nodes[:9]:
            assert reopened.node(agent, node.node_id) == node


def test_disk_full_cannot_publish_and_short_files_cannot_be_recovered(
    catalog, hot_history, monkeypatch
):
    scope, nodes = _main(hot_history)
    agent = scope.agent_id
    archive = AgentArchive(catalog.files, agent)
    first = catalog.publish(agent, "first", [(scope, nodes[:3])])
    pack = archive.directory / PACK_FILE
    original = pack.read_bytes()
    groups = [(scope, nodes[3:6])]

    def disk_full(stream, data):
        stream.write(data[:17])
        raise OSError(errno.ENOSPC, "no space")

    with monkeypatch.context() as patch:
        patch.setattr(archive_files, "_write_all", disk_full)
        with pytest.raises(OSError) as error:
            catalog.publish(agent, "retry", groups)
        assert error.value.errno == errno.ENOSPC
    assert catalog.end(agent) == first.published_end
    assert catalog.recover(agent) == 17
    assert pack.read_bytes() == original
    second = catalog.publish(agent, "retry", groups)
    with archive.open_block(second.blocks[0], published_end=second.published_end):
        pass
    with pytest.raises(ArchiveError, match="未在"):
        with archive.open_block(second.blocks[0], published_end=first.published_end):
            pytest.fail("未发布数据不能进入读面")
    pack.write_bytes(original[:-1])
    with pytest.raises(ArchiveError, match="短于|小于"):
        catalog.recover(agent)
    assert pack.read_bytes() == original[:-1]
    pack.unlink()
    with pytest.raises(ArchiveError, match="缺失"):
        catalog.recover(agent)
    with pytest.raises(ArchiveError, match="nodes-v1"):
        catalog.node(agent, nodes[0].node_id)


def test_competing_publishers_and_expired_idle_candidate(catalog, hot_history):
    scope, nodes = _main(hot_history)
    agent = scope.agent_id
    groups = [(scope, nodes[:5])]

    def publish():
        with closing(ArchiveCatalog(catalog.root)) as connection:
            return connection.publish(agent, "same", groups)

    with ThreadPoolExecutor(max_workers=2) as workers:
        left, right = workers.submit(publish), workers.submit(publish)
        assert left.result(timeout=10) == right.result(timeout=10)
    end = catalog.end(agent)
    catalog.db.execute(
        "UPDATE activity SET version=1 WHERE agent=? AND branch=?", (agent, scope.branch_id)
    )
    with pytest.raises(ArchiveError, match="候选已过期"):
        catalog.publish(agent, "idle", [(scope, nodes[5:])], expected_activity={scope.branch_id: 0})
    assert catalog.end(agent) == end
    assert catalog.node(agent, nodes[5].node_id) == nodes[5]
    assert catalog.recover(agent) > 0
    result = catalog.publish(
        agent, "idle", [(scope, nodes[5:])], expected_activity={scope.branch_id: 1}
    )
    assert result.previous_end == end


def test_short_writes_are_retried():
    class ShortWriter(BytesIO):
        def write(self, data):
            return super().write(data[: min(3, len(data))])

    stream = ShortWriter()
    archive_files._write_all(stream, b"archive-write")
    assert stream.getvalue() == b"archive-write"


def test_v1_fixed_sample_is_read_without_the_encoder():
    block = b64decode(
        "R0hBQ0JMSwABAH4AAAD1LvvLzKh64NdZirv5GkQWPDpTQWNKVS61debkrD9YIQEAAABhAQAAAHMBAAAA"
        "YgcAAAAAAAAABwAAAAAAAAABAAEABgAAAHBhcmVudAcAAAAAAAAABwAAAAAAAAABAAAAAABmAAAAagAAAI"
        "OQNpw+ItILUu0Ghpp6kyiW/TzKKzBIWAnkpUwdHVHbBgAAAHBhcmVudAUAAABlbmQtZCi1L/0gau0CAJQE"
        "VgAAAAcAAgAFAAAAZW5kLWQLAAAAdHVybl9mYWlsZWQUAAAAMjAyNi0xMi0xMVQwMDpaBgAAAHBhcmVudA"
        "Fp/////+Wksei0pQcAPwEgHIoSgapI0t0CRhsAHA=="
    )
    index = b64decode(
        "R0hBQ0lEWAABAEkAAAD5wVK+qgQ+5+r2/8PSjPjZpeeu59H65G+VuSHcZ+awDQEAAABhAQAAAAEAAAAAAAAA"
        "FgAAAAEAJRG7VTDKRcUIn1BQYvFLH1d+Sj9/yFXl9QpB+mE/4TsFAAAAZW5kLWQFAAAAZW5kLWQFAAAAZW5k"
        "LWQBAAAAYgcAAAAAAAAA"
    )
    position = IndexReader(_region(index), agent_id="a").find("end-d")
    assert position == NodePosition("b", 7)
    assert BlockReader(_region(block), agent_id="a").node(position.sequence) == ActionNode(
        7,
        "end-d",
        "s",
        "b",
        "parent",
        "t",
        "i",
        "turn_failed",
        "2026-12-11T00:00:00Z",
        None,
        "",
        "失败",
        2,
    )


def test_bounded_frame_counts_and_decoded_sizes(hot_history, monkeypatch):
    from ghrah.persistence import action_chain_archive_format as block_format
    from ghrah.persistence import action_chain_archive_wire as wire

    scope, nodes = _main(hot_history)
    block = encode_block(scope, nodes[:5], frame_nodes=2)
    magic, _, length, _ = wire.HEADER.unpack_from(block)
    directory = bytearray(block[wire.HEADER.size : wire.HEADER.size + length])
    # 定位第一帧声明的解压长度，保持其余字节和目录摘要正确。
    position = len(scope.encode()) + block_format._BLOCK.size + len(wire.text(None))
    decoded_size = position + 8 + 8 + 2 + 4 + 4
    original_size = int.from_bytes(directory[decoded_size : decoded_size + 4], "little")
    payload = block[wire.HEADER.size + length :]
    directory[decoded_size : decoded_size + 4] = (original_size - 2).to_bytes(4, "little")
    corrupt = wire.header(magic, directory) + payload
    with pytest.raises(ArchiveError, match="解压长度"):
        BlockReader(_region(corrupt), agent_id=scope.agent_id).node(nodes[0].sequence)
    directory[decoded_size : decoded_size + 4] = (block_format.MAX_DECODED_FRAME + 1).to_bytes(
        4, "little"
    )
    with pytest.raises(ArchiveError, match="目录范围"):
        BlockReader(_region(wire.header(magic, directory) + payload), agent_id=scope.agent_id)
    frame_max = max(len(block_format._encode_node(node)) for node in nodes[:4])
    monkeypatch.setattr(block_format, "MAX_DECODED_FRAME", frame_max)
    block = encode_block(scope, nodes[:4])
    assert BlockReader(_region(block), agent_id=scope.agent_id).history() == tuple(nodes[:4][::-1])
