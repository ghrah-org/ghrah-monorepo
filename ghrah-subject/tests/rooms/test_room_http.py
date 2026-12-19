"""通过真实 Kernel 与 Observer HTTP 入口复验离线单发，不启动模型。"""

import sqlite3
from contextlib import closing
from pathlib import Path

from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition


async def test_offline_room_delivery_reopens_through_observer(tmp_path: Path) -> None:
    manifest = model_edition(tmp_path, 1)
    send = "/api/project-room/messages"
    read = "/api/project-room/transcript"
    async with _edition(manifest, {}) as call:
        agent, ((room, target), (other, _)) = await _create_agent(call, None)
        scope = {"project_id": room.project_id, "room_id": room.room_id}
        body = {**agent, **scope, "client_request_id": "offline", "text": "保留排队消息"}
        receipt = await call(send, body)
        (delivery,) = receipt["deliveries"]
        assert receipt["created"] is True and delivery["state"] == "pending"
        assert delivery["turn_id"] is None and delivery["branch_id"] == target.branch_id
        await call(send, {**body, "room_id": other.room_id}, expected_error="IDEMPOTENCY_CONFLICT")
    with closing(
        sqlite3.connect((tmp_path / "subject/project.sqlite3").as_uri() + "?mode=ro", uri=True)
    ) as db:
        assert db.execute(
            "SELECT room_id,message_id,delivery_id,turn_id FROM room_turns"
        ).fetchall() == [(room.room_id, receipt["message_id"], delivery["delivery_id"], None)]
    async with _edition(manifest, {}) as call:
        assert await call(send, body) == {**receipt, "created": False}
        (item,) = (await call(read, scope))["turns"]
        assert (item["text"], item["delivery_id"], item["turn_id"]) == (
            body["text"],
            delivery["delivery_id"],
            None,
        )
        assert (await call(read, {**scope, "room_id": other.room_id}))["turns"] == []
        assert (await call("project/room-get", scope))["revision"] == 1
