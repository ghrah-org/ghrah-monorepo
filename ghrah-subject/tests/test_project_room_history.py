"""验证正式 Room 的归档、轮次分页和存量消息的原样回读。"""

import sqlite3
from contextlib import closing
from pathlib import Path

from ghrah.agents.directory import AgentTemplate
from ghrah.communication.records import DeliveryTarget, RoomAddress
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah_subject.agent_runtime.room_messages import RoomMessages


def test_history_archives_complete_batches_and_reads_them_on_demand(tmp_path: Path) -> None:
    database = tmp_path / "core.sqlite3"
    room = RoomAddress("project", "room")
    scope = {"project_id": room.project_id, "room_id": room.room_id}
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        runs = []
        targets = []
        for name in ("甲", "乙"):
            agent = core.agents.create(name, "worker")
            (session,) = core.agents.sessions(agent.agent_id)
            targets.append(DeliveryTarget(agent.agent_id, session.session_id))
            runs.append(core.agents.attach_run(agent.agent_id, f"run-{agent.agent_id}"))

        def submit(number: int, address: RoomAddress = room) -> None:
            core.messages.accept_external_many(
                "viewer", targets, Submission(f"request-{number}", str(number)), room=address
            )
            for run in runs:
                core.messages.complete(core.messages.claim(run), f"回复 {number}")

        submit(-1, RoomAddress("other-project", room.room_id))
        for number in range(15):
            submit(number)
        with closing(sqlite3.connect(database)) as writer, writer:
            writer.execute("""
                UPDATE deliveries SET finished_at = '2000-01-01T00:00:00+00:00'
                WHERE message_id IN (SELECT message_id FROM messages
                    WHERE client_request_id IN ('request-0', 'request-1', 'request-2'))
            """)
        ports = RoomMessages(core)
        hot = ports.read(**scope).value
        assert hot["archive_through"] == "8"
        earlier = ports.read(**scope, before=hot["next_before"]).value
        assert [row["text"] for row in earlier["turns"]] == ["3", "3", "4", "4"]
        assert earlier["next_before"] == "9"
        assert ports.archive(project_id="other-project", room_id=room.room_id).value == {
            "changed": False
        }
        assert ports.archive(**scope).value == {"changed": True}
        assert ports.archive(**scope).value == {"changed": False}
        submit(15)

    with open_core(database) as core:
        ports = RoomMessages(core)
        hot = ports.read(**scope).value
        assert hot["archive_through"] == "12"
        assert {row["text"] for row in hot["turns"]} == {str(n) for n in range(6, 16)}
        live = ports.read(**scope, before=hot["next_before"]).value
        assert [row["text"] for row in live["turns"]] == ["5", "5"]
        archive = ports.read(**scope, before=live["next_before"]).value
        assert [row["text"] for row in archive["turns"]] == [str(n) for n in range(5) for _ in runs]
        assert archive["turns"][0]["reply"]["text"] == "回复 0"
        assert archive["next_before"] is None
        other = ports.read(project_id="other-project", room_id=room.room_id).value
        assert other["archive_through"] == "0" and other["next_before"] is None
