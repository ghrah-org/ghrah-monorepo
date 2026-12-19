"""成员页、预览和投递资格的独立断言。"""

from dataclasses import replace

import pytest
from ghrah_subject.bootstrap.room_queries import room_queries
from ghrah_subject.entity.common import SubjectError
from ghrah_subject.entity.room_members import RoomMember, RoomMemberListInputDTO
from ghrah_subject.rooms import Rooms
from ghrah_subject.service.room_members.queries import RoomMemberQueries
from ghrah_subject.storage import open_database


class MemberMemory:
    def __init__(self, sample, items):
        self.sample = sample
        self.items = items

    def members(self, project_id, room_id, after, count, include_removed):
        if project_id != self.sample.project or room_id != self.sample.room:
            return None
        return tuple(m for m in self.items if m.agent_id > after and (include_removed or m.active))[
            :count
        ]


def _seed(db, sample):
    # 有意让已归档成员保留活动关系，退出成员仍保留分支。
    items = tuple(
        RoomMember(f"{n:032x}", sample.branch, f"成员{n}", n != 3, n == 2) for n in range(1, 25)
    )
    for item in reversed(items):
        db.execute(
            """INSERT INTO project_agents
               (agent_id, project_id, name, description, template_id, template_revision, archived)
               SELECT ?, project_id, ?, '', template_id, template_revision, ?
               FROM project_agents WHERE agent_id=?""",
            (item.agent_id, item.name, item.archived, sample.agent),
        )
        db.execute(
            "INSERT INTO room_members(room_id,agent_id,default_branch_id,active) VALUES (?,?,?,?)",
            (sample.room, item.agent_id, sample.branch, item.active),
        )
    db.executemany(
        "INSERT INTO agent_deletions(agent_id,finished) VALUES (?,?)",
        [(items[0].agent_id, 0), (items[3].agent_id, 1)],
    )
    return items


@pytest.fixture(params=["memory", "sqlite"])
def members(request, sample):
    with open_database(sample.path) as db:
        items = _seed(db, sample)
        visible = tuple(m for i, m in enumerate(items) if i not in (0, 3))
        if request.param == "sqlite":
            db.execute("PRAGMA query_only=ON")
            before = db.total_changes
            yield room_queries(db).members, visible
            assert not db.in_transaction and db.total_changes == before
            return
    yield RoomMemberQueries(MemberMemory(sample, visible)), visible


def test_member_cursor_uses_last_visible_identity_and_keeps_archived_status(members, sample):
    queries, visible = members
    active = tuple(m for m in visible if m.active)
    query = RoomMemberListInputDTO(**sample.scope)
    first = queries.list(query)
    assert len(first.items) == 20 and first.items == active[:20]
    assert first.items[0].archived is True and first.items[0].active is True
    assert first.next_cursor == active[19].agent_id
    last = queries.list(replace(query, cursor=first.next_cursor))
    assert last.items == active[20:] and last.next_cursor is None
    history = queries.list(replace(query, include_removed=True, limit=3))
    assert history.items == visible[:3] and history.items[1].active is False
    assert history.next_cursor == visible[2].agent_id
    with pytest.raises(SubjectError) as exc:
        queries.list(replace(query, project_id=sample.foreign))
    assert exc.value.code == "NOT_FOUND"


async def test_preview_matches_all_active_pages_and_excludes_deletions(host, sample):
    with open_database(sample.path) as db:
        records = _seed(db, sample)
    async with host.running():
        summary = await host.request("room_get", {**sample.scope, "include_member_summary": True})
        page = await host.request(
            "room_list", {"project_id": sample.project, "include_member_summary": True}
        )
        assert summary in page["items"]
        assert next(item for item in page["items"] if item["room_id"] == sample.other)[
            "member_summary"
        ] == {
            "count": 0,
            "preview": [],
        }
        for removed in (False, True):
            items, cursor = [], None
            while True:
                result = await host.request(
                    "room_member_list",
                    {**sample.scope, "include_removed": removed, "limit": 7, "cursor": cursor},
                )
                items.extend(result["items"])
                cursor = result["next_cursor"]
                if cursor is None:
                    break
                assert cursor == items[-1]["agent_id"]
            assert [item["agent_id"] for item in items] == [
                m.agent_id
                for i, m in enumerate(records)
                if i not in (0, 3) and (removed or m.active)
            ]
            if not removed:
                assert summary["member_summary"] == {
                    "count": len(items),
                    "preview": [
                        {"agent_id": item["agent_id"], "name": item["name"]} for item in items[:4]
                    ],
                }
        assert await host.request(
            "room_member_list", {**sample.scope, "room_id": sample.other}
        ) == {"items": [], "next_cursor": None}


def test_member_page_byte_budget_and_too_large_single_item(sample):
    with open_database(sample.path) as db:
        items = _seed(db, sample)
        members = room_queries(db).members
        db.execute("UPDATE project_agents SET name=?", ("长" * 7000,))
        request = RoomMemberListInputDTO(**sample.scope)
        first = members.list(request)
        assert len(first.items) == 1 and first.next_cursor == items[1].agent_id
        assert (
            members.list(replace(request, cursor=first.next_cursor)).items[0].agent_id
            == items[4].agent_id
        )
        db.execute("UPDATE project_agents SET name=?", ("长" * 13000,))
        with pytest.raises(SubjectError) as exc:
            members.list(request)
        assert exc.value.code == "RECORD_TOO_LARGE"


async def test_history_keeps_author_when_member_is_no_longer_selectable(host, sample):
    async with host.running():
        await host.join()
        await host.request(
            "room_chat_send",
            {**sample.target, "client_request_id": "old", "text": "旧消息"},
            calls=["room_message_append"],
            changed=True,
        )
    with open_database(sample.path) as db:
        db.execute("UPDATE project_agents SET archived=1 WHERE agent_id=?", (sample.agent,))
    async with host.running():
        (member,) = (await host.request("room_member_list", sample.scope))["items"]
        assert member["archived"] is True and member["active"] is True
        await host.request(
            "room_chat_send",
            {**sample.target, "client_request_id": "new", "text": "不投递"},
            error="ROOM_READ_ONLY",
        )
    with open_database(sample.path) as db:
        db.execute("UPDATE room_members SET active=0 WHERE agent_id=?", (sample.agent,))
        db.execute("INSERT INTO agent_deletions(agent_id,finished) VALUES (?,1)", (sample.agent,))
        rooms = Rooms(db)
        assert not rooms.agent_room_deliveries(sample.project, sample.agent)
        assert (
            rooms.agent_room_delivery(sample.project, sample.agent, sample.room)["active"] is False
        )
    async with host.running():
        assert not (
            await host.request("room_member_list", {**sample.scope, "include_removed": True})
        )["items"]
        history = await host.request("room_chat_read", sample.scope, calls=["room_transcript_read"])
        (turn,) = history["turns"]
        assert (turn["agent_id"], turn["agent_name"], turn["text"]) == (
            sample.agent,
            "registered",
            "旧消息",
        )
