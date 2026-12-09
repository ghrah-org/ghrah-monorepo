import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
from ghrah_core import open_core
from ghrah_core.agent_directory import AgentTemplate
from ghrah_core.core_schema import DEFAULT_AGENT_ID, DEFAULT_SESSION_ID
from ghrah_core.message_records import DeliveryState
from ghrah_core.messages import Submission
from ghrah_core.store import open_store


def test_fixed_chat_v1_upgrade_preserves_ids_history_and_queue(tmp_path):
    database = tmp_path / "chat.sqlite3"
    with open_store(database) as old:
        completed = old.accept(Submission("first", "旧消息"))
        old.claim()
        old.settle(completed.turn_id, reply="旧回复")
        running = old.accept(Submission("second", "执行中"))
        old.claim()
        pending = old.accept(Submission("third", "排队中"))
        old_view = old.recent()["turns"][0]
        alias = tmp_path / "alias.sqlite3"
        alias.symlink_to(database)
        with pytest.raises(ValueError, match="已有运行实例"), open_core(alias):
            pytest.fail("同一数据根被两个 Core 入口打开")
    with open_core(database) as core:
        restored = core.messages.mailbox(DEFAULT_AGENT_ID, DEFAULT_SESSION_ID)
        assert [turn.turn_id for turn in restored] == [
            completed.turn_id,
            running.turn_id,
            pending.turn_id,
        ]
        assert [turn.delivery.state for turn in restored] == [
            DeliveryState.COMPLETED,
            DeliveryState.INTERRUPTED,
            DeliveryState.PENDING,
        ]
        assert restored[0].reply.message_id == old_view["reply_id"]
        assert restored[0].reply.reply_to == completed.message_id
        assert restored[1].delivery.error == "TURN_INTERRUPTED"
        again = core.messages.accept_external(
            "room",
            core.messages.default_target(DEFAULT_AGENT_ID, DEFAULT_SESSION_ID),
            Submission("first", "旧消息"),
        )
        assert not again.created and again.turn == restored[0]
        run = core.agents.attach_run(DEFAULT_AGENT_ID, "import-run")
        claim = core.messages.claim(run)
        assert claim.turn.turn_id == pending.turn_id
        assert [message.text for message in core.messages.context(claim)] == ["旧消息", "旧回复"]
    with open_core(database) as core:
        assert len(core.messages.mailbox(DEFAULT_AGENT_ID, DEFAULT_SESSION_ID)) == 3


def test_reject_unknown_database_without_changing_its_ownership(tmp_path):
    database = tmp_path / "foreign.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE other (name TEXT)")
    with pytest.raises(ValueError, match="版本不兼容"), open_core(database):
        pytest.fail("未识别数据库被打开")
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA application_id").fetchone() == (0,)
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [("other",)]


def test_open_core_recovers_a_previous_owner_that_exited_without_cleanup(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("甲", "worker")
        (session,) = core.agents.sessions(agent.agent_id)
        for key in ("claimed", "queued"):
            core.messages.accept_external(
                "room",
                core.messages.default_target(agent.agent_id, session.session_id),
                Submission(key, "问题"),
            )

    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
import sys
from pathlib import Path
from ghrah_core import open_core

with open_core(Path(sys.argv[1])) as core:
    run = core.agents.attach_run(sys.argv[2], "crashed-run")
    assert core.messages.claim(run).turn.message.client_request_id == "claimed"
    os._exit(0)
""",
            str(database),
            agent.agent_id,
        ],
        check=True,
        timeout=10,
    )
    with open_core(database) as core:
        assert core.agents.get(agent.agent_id).instance_id is None
        interrupted, pending = core.messages.mailbox(agent.agent_id, session.session_id)
        assert interrupted.delivery.state == DeliveryState.INTERRUPTED
        assert interrupted.delivery.error == "TURN_INTERRUPTED"
        assert pending.delivery.state == DeliveryState.PENDING
        run = core.agents.attach_run(agent.agent_id, "replacement")
        assert core.messages.claim(run).turn.turn_id == pending.turn_id
