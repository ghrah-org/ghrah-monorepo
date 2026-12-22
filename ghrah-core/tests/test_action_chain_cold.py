import os
import sqlite3
from contextlib import closing
from multiprocessing import get_context

import pytest
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.chat.content import ContentBlock
from ghrah.legacy.communication.queries import turn_has_attachments
from ghrah.legacy.communication.records import BranchTarget, RoomAddress
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.action_chain_archive_file import (
    PACK_FILE,
    AgentArchive,
    ArchiveWriter,
)
from ghrah.legacy.persistence.action_chain_archives import ActionArchives
from test_action_chain_archive import ECHO, _echo
from test_action_chain_archive import hot_history as hot_history


def test_derived_model_context_uses_visible_prefixes_across_rooms(tmp_path, monkeypatch):
    database = tmp_path / "core.sqlite3"
    room = RoomAddress("project", "room-a")
    other_room = RoomAddress("project", "room-b")
    with open_core(database, templates=(AgentTemplate("test"),)) as core:
        agent = core.agents.create("上下文测试", "test").agent_id
        context, _ = core.contexts.create_branch(agent, "上下文", "context")
        main_id = context["branch_id"]
        run = core.agents.attach_run(agent, "running")

        def send(branch, key, address=room, *, attachment=False):
            blocks = (
                (ContentBlock("text", key), ContentBlock("file", "a" * 32)) if attachment else ()
            )
            return core.messages.accept_external_many(
                "viewer", (BranchTarget(agent, branch),), Submission(key, key, blocks), room=address
            ).deliveries[0]

        def finish(branch, key, address=room, *, attachment=False):
            turn = send(branch, key, address, attachment=attachment)
            claim = core.claim_next(run, 1)
            assert claim.turn.delivery.delivery_id == turn.delivery.delivery_id
            return core.messages.complete(claim, f"回复 {key}")

        def reply_node(turn):
            return next(
                node.node_id
                for node in core.action_chains.history(agent, turn.delivery.branch_id, limit=100)
                if node.turn_id == turn.turn_id and node.kind == "reply_adopted"
            )

        main_turns = []
        for i in range(44):
            turn = finish(
                main_id,
                f"main-{i}",
                other_room if i % 4 == 3 else room,
                attachment=i in (12, 42),
            )
            main_turns.append(turn)
            if i not in (8, 10, 42):
                continue
            node_id = core.action_chains.nodes.append(
                agent, main_id, reply_node(turn), "summary_adopted"
            )
            with closing(sqlite3.connect(database)) as db, db:
                db.execute(
                    """INSERT INTO branch_summary_versions
                       (node_id, agent_id, branch_id, first_turn_id,
                        last_turn_id, through_sequence, summary)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        node_id,
                        agent,
                        main_id,
                        turn.turn_id,
                        turn.turn_id,
                        turn.delivery.sequence,
                        f"摘要 {i}",
                    ),
                )
        fork, _ = core.contexts.fork(
            agent,
            main_id,
            reply_node(main_turns[30]),
            "派生",
            "fork",
        )
        fork_id = fork["branch_id"]
        fork_turns = [finish(fork_id, f"fork-{i}") for i in range(3)]
        nested, _ = core.contexts.fork(
            agent,
            fork_id,
            reply_node(fork_turns[-1]),
            "再派生",
            "nested",
        )
        finish(fork_id, "fork-hidden", attachment=True)

        assert core.archives.seal_branch(agent, main_id, "seal-main")
        assert core.archives.seal_branch(agent, fork_id, "seal-fork")
        incoming = send(nested["branch_id"], "next")

        def unexpected_walk(*_args):
            pytest.fail("已知轮次终点和分支前缀后，模型输入仍请求了连续冷节点")

        with monkeypatch.context() as patch, closing(sqlite3.connect(database)) as db:
            patch.setattr(ActionArchives, "path", unexpected_walk)
            db.row_factory = sqlite3.Row
            assert turn_has_attachments(db, incoming)
        claim = core.claim_next(run, 1)
        assert claim.turn.delivery.delivery_id == incoming.delivery.delivery_id
        monkeypatch.setattr(ActionArchives, "path", unexpected_walk)
        visible = main_turns[11:31] + fork_turns
        expected = ["此前对话摘要：\n摘要 10"]
        expected += [text for turn in visible for text in (turn.message.text, turn.reply.text)]
        assert [message.text for message in core.messages.context(claim)] == expected


def test_cold_head_fork_context_continue_and_reopen(hot_history):
    from ghrah.legacy.communication.records import TurnControlCommand

    data = hot_history
    main = (data.agent, data.main)
    branch, hot_path = data.paths[main]
    archive_dir = data.database.with_name(data.database.name + ".archive")
    with open_core(data.database, tools={ECHO: _echo}) as core:
        assert core.archives.seal_branch(data.agent, data.nested, "paused") is None
        assert not archive_dir.exists()
        receipt = core.archives.seal_branch(*main, "main-old")
        assert receipt is not None
        assert len(receipt.blocks) >= 2
        assert core.archives.seal_branch(*main, "main-old") == receipt
        with pytest.raises(CoreError, match="不同"):
            core.archives.seal_branch(*main, "main-old", keep_recent=1)
        assert core.action_chains.history(*main, limit=100) == hot_path
        assert core.action_chains.node(main[0], hot_path[0].node_id) == hot_path[0]
        with closing(sqlite3.connect(data.database)) as db:
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            assert not db.execute(
                "SELECT 1 FROM action_chain_nodes WHERE node_id=?", (hot_path[0].node_id,)
            ).fetchone()
        cold = next(node for node in hot_path if node.kind == "tool_returned")
        first_end = next(
            node
            for node in hot_path
            if node.turn_id == cold.turn_id and core.action_chains.nodes.settlement(node, data.main)
        )
        inside, _ = core.contexts.fork(*main, cold.node_id, "工具中派生", "cold-inner")
        outside, _ = core.contexts.fork(*main, first_end.node_id, "完成后派生", "cold-end")
        outside_scope = (main[0], outside["branch_id"])
        with pytest.raises(CoreError, match="节点不属于"):
            core.contexts.fork(*outside_scope, branch.head_node_id, "不可见", "wrong-scope")
        for scope, (_, expected) in data.paths.items():
            first = core.action_chains.history(*scope, limit=3)
            remaining = core.action_chains.history(*scope, before=first[-1].sequence, limit=100)
            assert first + remaining == expected
        run = core.agents.attach_run(data.agent, "cold-run")
        for scope, expected in ((inside, None), (outside, ["工具" * 30, "工具完成"])):
            target = BranchTarget(data.agent, scope["branch_id"])
            core.messages.accept_external_many(
                "viewer", (target,), Submission(scope["branch_id"], "新轮次")
            )
            claim = core.claim_next(run, 1)
            context = core.messages.context(claim)
            if expected is None:
                (fragment,) = context
                assert "回执" in fragment.text and cold.node_id in fragment.text
                assert "工具完成" not in fragment.text and "工具" * 30 in fragment.text
            else:
                assert [message.text for message in context] == expected
            core.messages.complete(claim, "派生已完成")
        core.messages.accept_external_many(
            "viewer",
            (BranchTarget(data.agent, data.main),),
            Submission("continue-main", "主链继续"),
        )
        claim = core.claim_next(run, 1)
        start = core.action_chains.history(*main, limit=1)[0]
        assert start.parent_node_id == branch.head_node_id
        assert start.sequence > max(node.sequence for rows in data.nodes.values() for node in rows)
        assert "测试摘要" in core.messages.context(claim)[0].text
        end = core.messages.complete(claim, "冷头续写完成")
        assert core.archives.seal_branch(*main, "continued") is not None
    with open_core(data.database, tools={ECHO: _echo}) as core:
        newest = core.action_chains.history(*main, limit=100)
        assert newest[0].kind == "reply_adopted" and newest[0].call_id == end.reply.message_id
        assert newest[2:] == hot_path
        with pytest.raises(CoreError, match="节点不存在"):
            core.action_chains.node(data.other, cold.node_id)
        assert core.action_chains.node(main[0], cold.node_id) == cold
        paused = data.paused
        delivery = paused.delivery
        core.messages.controls.request(
            data.agent,
            TurnControlCommand(
                delivery.branch_id,
                paused.turn_id,
                delivery.delivery_id,
                delivery.execution_generation,
                "resume",
            ),
            "resume",
        )
        run = core.agents.attach_run(data.agent, "reopened")
        resumed = core.claim_next(run, 1)
        assert resumed.turn.delivery.delivery_id == paused.delivery.delivery_id
        assert resumed.configuration.configuration.system_prompt == "派生提示"
        core.messages.complete(resumed, "暂停轮次已续跑")


def _crash_on_publish(db, scope, phase):
    from ghrah.legacy.persistence import action_chain_archives

    if phase == "before":

        def stop(*_args):
            os._exit(86)

        ActionArchives._publish = stop
    else:
        transaction = action_chain_archives.transaction

        from contextlib import contextmanager

        @contextmanager
        def stop_after_commit(db):
            with transaction(db):
                yield
            os._exit(86)

        action_chain_archives.transaction = stop_after_commit
    with open_core(db) as core:
        core.archives.seal_branch(*scope, "crash-production")


@pytest.mark.parametrize("phase", ["before", "after"])
def test_core_reopen_recovers_sql_publication_cut(hot_history, phase):
    data = hot_history
    scope = (data.agent, data.main)
    _, expected = data.paths[scope]
    with open_core(data.database) as core:
        first = core.archives.seal_branch(*scope, "base", keep_recent=6)
        assert first is not None
    child = get_context("spawn").Process(
        target=_crash_on_publish, args=(data.database, scope, phase)
    )
    child.start()
    child.join(15)
    if child.is_alive():
        child.kill()
        child.join()
    assert child.exitcode == 86
    root = data.database.with_name(data.database.name + ".archive")
    archive = AgentArchive(root, data.agent)
    with open_core(data.database) as core:
        with closing(sqlite3.connect(data.database)) as db:
            end = db.execute("SELECT max(published_end) FROM action_archive_batches").fetchone()[0]
        assert (end > first.published_end) == (phase == "after")
        assert (archive.directory / PACK_FILE).stat().st_size == end
        assert core.action_chains.history(*scope, limit=100) == expected
        resumed = core.archives.seal_branch(*scope, "crash-production")
        assert resumed.previous_end == first.published_end
        assert core.archives.seal_branch(*scope, "crash-production") == resumed
        assert core.action_chains.history(*scope, limit=100) == expected


def test_seal_rechecks_branch_activity_before_publish(hot_history, monkeypatch):
    from ghrah.legacy.communication.records import BranchTarget
    from ghrah.legacy.communication.submission import Submission

    data = hot_history
    scope = (data.agent, data.main)
    append = ArchiveWriter.append
    with open_core(data.database) as core:

        def append_with_new_delivery(self, end, prepared):
            receipt = append(self, end, prepared)
            core.messages.accept_external_many(
                "viewer", (BranchTarget(data.agent, data.main),), Submission("reopen", "更早抵达")
            )
            return receipt

        monkeypatch.setattr(ArchiveWriter, "append", append_with_new_delivery)
        with pytest.raises(CoreError, match="状态已变化"):
            core.archives.seal_branch(*scope, "race")
        assert core.archives.seal_branch(*scope, "race") is None
        with closing(sqlite3.connect(data.database)) as db:
            assert db.execute("SELECT count(*) FROM action_archive_batches").fetchone() == (0,)
        assert core.action_chains.history(*scope, limit=100) == data.paths[scope][1]


def test_old_sql_snapshot_and_bad_pack_isolation(hot_history):
    data = hot_history
    main = (data.agent, data.main)
    cold = data.paths[main][1][0]
    other = next(scope for scope in data.paths if scope[0] == data.other)
    with open_core(data.database) as core, closing(sqlite3.connect(data.database)) as old:
        old.execute("BEGIN")
        assert old.execute(
            "SELECT count(*) FROM action_chain_nodes WHERE node_id=?", (cold.node_id,)
        ).fetchone() == (1,)
        assert core.archives.seal_branch(*main, "cold") is not None
        assert old.execute("SELECT count(*) FROM action_archive_batches").fetchone() == (0,)
        assert old.execute(
            "SELECT count(*) FROM action_chain_nodes WHERE node_id=?", (cold.node_id,)
        ).fetchone() == (1,)
    root = data.database.with_name(data.database.name + ".archive")
    pack = AgentArchive(root, data.agent).directory / PACK_FILE
    original = pack.read_bytes()
    pack.write_bytes(original[:-1])
    with open_core(data.database) as core:
        assert pack.read_bytes() == original[:-1]
        with pytest.raises(CoreError) as failure:
            core.action_chains.node(main[0], cold.node_id)
        assert failure.value.code == "ACTION_CHAIN_ARCHIVE_UNAVAILABLE"
        assert data.agent in str(failure.value)
        assert core.action_chains.history(*other, limit=100) == data.paths[other][1]
        assert core.archives.seal_branch(*other, "peer") is not None
