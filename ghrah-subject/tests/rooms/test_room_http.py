"""通过真实 Kernel 与 Observer HTTP 入口复验离线单发，不启动模型。"""

import sqlite3
from contextlib import closing
from pathlib import Path

from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition


async def test_offline_room_delivery_reopens_through_observer(tmp_path: Path) -> None:
    """重启后以携带私有列的原库复查公开读写及首次回执。"""
    manifest = model_edition(tmp_path, 1)
    send = "/api/project-room/messages"
    read = "/api/project-room/transcript"
    async with _edition(manifest, {}) as call:
        agent, ((room, target), (other, other_target)) = await _create_agent(call, None)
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
    with closing(sqlite3.connect(tmp_path / "subject/project.sqlite3")) as db:
        for table in ("rooms", "room_members", "project_agents"):
            db.execute(f"ALTER TABLE {table} ADD COLUMN private_probe TEXT DEFAULT 'hidden'")
        db.execute("""UPDATE requests SET result=json_set(result, '$.private_probe', 'hidden',
                    '$.member_summary', json_object('private_probe','hidden'))
                    WHERE action='room_create' AND request_id='a'""")
        db.commit()
    async with _edition(manifest, {}) as call:
        detail = await call("project/room-get", {**scope, "include_member_summary": True})
        assert set(detail) == {*scope, "name", "archived", "revision", "member_summary"}
        assert detail["member_summary"] == {
            "count": 1,
            "preview": [{"agent_id": agent["agent_id"], "name": "受管 Agent"}],
        }
        page = await call(
            "project/room-list", {"project_id": room.project_id, "include_member_summary": True}
        )
        assert detail in page["items"] and all(
            item.keys() == detail.keys() for item in page["items"]
        )
        (member,) = (await call("project/room-member-list", scope))["items"]
        assert member == {
            **detail["member_summary"]["preview"][0],
            "active": True,
            "archived": False,
            "default_branch_id": target.branch_id,
        }
        for _ in range(2):
            assert await call(
                "project/room-create",
                {"request_id": "a", "name": "甲室", "project_id": room.project_id},
            ) == {**scope, "name": "甲室", "archived": False, "revision": 0}
        create = {"request_id": "fresh", "name": " 新室 ", "project_id": room.project_id}
        first = await call("project/room-create", create)
        fresh = {"project_id": room.project_id, "room_id": first["room_id"]}
        assert first == {**fresh, "name": "新室", "archived": False, "revision": 0}
        for revision, action in enumerate(("room-update", "room-archive", "room-restore")):
            args = {**fresh, "expected_revision": revision}
            if action == "room-update":
                args["name"] = "新名称"
            assert await call(f"project/{action}", args) == {
                **fresh,
                "name": "新名称",
                "archived": action == "room-archive",
                "revision": revision + 1,
            }
        assert await call("project/room-create", create) == first
        member_scope = {**fresh, "agent_id": agent["agent_id"]}
        for revision, (route, branch) in enumerate(
            (
                ("project/room-member-add", target.branch_id),
                ("/api/project-room/default-branch", other_target.branch_id),
                ("project/room-member-remove", None),
            ),
            start=3,
        ):
            args = {**member_scope, "expected_revision": revision}
            if branch is not None:
                args["branch_id"] = branch
            assert await call(route, args) == {
                "room_id": fresh["room_id"],
                "agent_id": agent["agent_id"],
                "active": branch is not None,
                "default_branch_id": branch or other_target.branch_id,
                "revision": revision + 1,
            }
        assert await call(send, body) == {**receipt, "created": False}
        (item,) = (await call(read, scope))["turns"]
        assert (item["text"], item["delivery_id"], item["turn_id"]) == (
            body["text"],
            delivery["delivery_id"],
            None,
        )
        assert (await call(read, {**scope, "room_id": other.room_id}))["turns"] == []
        assert (await call("project/room-get", scope))["revision"] == 1
