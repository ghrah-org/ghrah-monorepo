"""独立列举资源、调用许可和 HTTP 契约，用真实装配的入口逐项核对。"""

from base64 import b64decode, b64encode
from dataclasses import replace

import pytest
from ghrah_kernel.provider import ProviderFault

from .host import BROWSER, manifest

DIRECTORY = {
    "room_list": "room-list",
    "room_get": "room-get",
    "room_create": "room-create",
    "room_update": "room-update",
    "room_archive": "room-archive",
    "room_restore": "room-restore",
}
MEMBERS = {
    "room_member_list": "room-member-list",
    "room_member_add": "room-member-add",
    "room_member_remove": "room-member-remove",
}
CHAT = {
    "room_chat_read": "transcript",
    "room_chat_send": "messages",
    "room_member_set_default_branch": "default-branch",
    "room_chat_archive_history": "transcript/archive",
    "room_human_input_respond": "respond",
}
ATTACHMENTS = {
    "room_attachment_reserve": "attachment-reserve",
    "room_attachment_read": "attachment-read",
    "room_attachment_begin": "attachment-upload",
}
UPLOAD = {
    "append": "room_attachment_append",
    "finish": "room_attachment_finish",
    "abort": "room_attachment_abort",
}
ALL = set(DIRECTORY) | set(MEMBERS) | set(CHAT) | set(ATTACHMENTS) | set(UPLOAD.values())
COLLECTION = {"room_list", "room_create"}
SINGLE = (set(DIRECTORY) - COLLECTION) | set(MEMBERS) | set(CHAT) | {"room_attachment_read"}


def _expected_routes(actions, managed):
    result = {}
    for action, suffix in (DIRECTORY | MEMBERS | CHAT | ATTACHMENTS).items():
        if action not in actions:
            continue
        root = (
            "/api/subject/project/"
            if action in DIRECTORY or action in MEMBERS
            else "/api/project-room/"
        )
        route = {"method": "POST", "path": root + suffix, "action": action}
        if action == "room_chat_send":
            route["request_body_bytes"] = 393216
        if action == "room_human_input_respond" and not managed:
            route["request_body_bytes"] = "rpc"
        if action == "room_attachment_begin":
            route["upload"] = {**UPLOAD, "max_bytes": 8388608, "requires_upload_token": True}
        result[action] = route
    return result


def _room_actions(grant):
    actions = [a for a in grant["actions"] if a.startswith("room_")]
    assert len(set(actions)) == len(actions)
    assert set(grant["grant"]["allowed_actions"]) == set(grant["actions"])
    return set(actions)


@pytest.mark.parametrize("managed", [False, True], ids=["traditional", "managed"])
@pytest.mark.parametrize("basic", [True, False], ids=["directory", "abilities"])
async def test_publication_and_grants(host, sample, basic, managed):
    expected = set(DIRECTORY) if basic else ALL
    async with host.running(basic=basic, managed=managed):
        assert len(ALL) == 20
        declared = manifest("subject-project-v2/services/subject.toml")["schemes"]["project"][
            "actions"
        ]
        room_actions = [action for action in declared if action.startswith("room_")]
        assert len(room_actions) == len(ALL) and set(room_actions) == ALL
        assert _room_actions(host.open(BROWSER, "/browser")) == expected
        with pytest.raises(ProviderFault) as missing:
            host.open(BROWSER, f"/projects/{sample.foreign}/rooms/{sample.room}")
        assert (missing.value.code, missing.value.effect) == ("NOT_FOUND", "NO_EFFECT")
        routes = [r for r in await host.publish(managed) if r["action"].startswith("room_")]
        assert len(routes) == (6 if basic else 17)
        assert {r["action"]: r for r in routes} == _expected_routes(expected, managed)
        assert {k: v for k, v in host.payloads["project"].items() if k.startswith("room_")} == {
            "room_chat_send": ["request"],
            "room_human_input_respond": ["request"],
        }
        if managed and not basic:
            settings = manifest("subject-abilities-v2/distribution.toml")["settings"]
            assert [
                v
                for v in settings["observer"]["rpc_request_actions"]["subject"]
                if v.startswith("room_")
            ] == ["room_human_input_respond"]
        collection = f"/projects/{sample.project}/rooms"
        for path, actions in ((collection, COLLECTION), (collection + "/" + sample.room, SINGLE)):
            assert _room_actions(host.open(BROWSER, path)) == actions & expected
        with pytest.raises(ProviderFault, match="Observer") as denied:
            host.open(replace(BROWSER, principal="outsider"), "/browser")
        assert (denied.value.code, denied.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")


@pytest.mark.parametrize(
    ("chat", "revoke", "hidden"),
    [
        (False, (), set(CHAT)),
        (True, ("room_human_input_respond",), {"room_human_input_respond"}),
        (True, ("room_attachment_finish",), set(ATTACHMENTS) | set(UPLOAD.values())),
    ],
)
async def test_unpublished_actions_stay_off_browser(host, sample, chat, revoke, hidden):
    async with host.running(chat=chat, revoke=revoke):
        actions = ALL - hidden
        assert _room_actions(host.open(BROWSER, "/browser")) == actions
        routes = await host.publish(False)
        assert {
            r["action"]: r for r in routes if r["action"].startswith("room_")
        } == _expected_routes(actions, False)
        path = f"/projects/{sample.project}/rooms/{sample.room}"
        assert _room_actions(host.open(BROWSER, path)) == SINGLE - set(revoke)
        if not chat:
            await host.request(
                "room_human_input_respond",
                {"agent_id": sample.agent, "request_id": "missing", "answers": None},
                path=path,
                error="ACCESS_DENIED",
            )


async def test_malformed_browser_requests_never_reach_core(host, sample):
    async with host.running():
        for action in sorted(ALL):
            await host.request(
                action, {**sample.scope, "principal": "owner"}, error="INVALID_ARGUMENT"
            )
        assert not host.rows("SELECT 1 FROM room_members")
        assert not host.rows("SELECT 1 FROM room_turns")
        assert not host.rows("SELECT 1 FROM room_attachments")
        assert host.rows("SELECT COUNT(*) FROM rooms") == [(2,)]


async def test_resource_binding_and_directory_round_trip(host, sample):
    async with host.running():
        path = f"/projects/{sample.project}/rooms"
        await host.request(
            "room_list", {"project_id": sample.foreign}, path=path, error="INVALID_ARGUMENT"
        )
        await host.request(
            "room_create",
            {"request_id": "new", "name": "第三室", "principal": "other"},
            path=path,
            error="INVALID_ARGUMENT",
        )
        args = {"request_id": "new", "name": "第三室"}
        room = await host.request("room_create", args, path=path, changed=True)
        key = room["room_id"]
        assert room == {
            "room_id": key,
            "project_id": sample.project,
            "name": "第三室",
            "archived": False,
            "revision": 0,
        }
        assert await host.request("room_create", {**args, "project_id": sample.project}) == room
        await host.request(
            "room_create", {**args, "name": "其他"}, path=path, error="IDEMPOTENCY_CONFLICT"
        )
        assert host.rows(
            "SELECT COUNT(*) FROM requests WHERE action='room_create' AND request_id='new'"
        ) == [(1,)]
        page = await host.request("room_list", {}, path=path)
        assert set(page) == {"items", "next_cursor"} and page["next_cursor"] is None
        assert [r["room_id"] for r in page["items"]] == sorted([sample.room, sample.other, key])
        assert room in page["items"]
        item = path + "/" + key
        await host.request(
            "room_get", {"room_id": sample.other}, path=item, error="INVALID_ARGUMENT"
        )
        assert await host.request("room_get", {}, path=item) == room
        for rev, (action, extra) in enumerate(
            (("room_update", {"name": "更名"}), ("room_archive", {}), ("room_restore", {}))
        ):
            body = {"expected_revision": rev, **extra}
            result = await host.request(
                action, body, path=item, room_id=key, revision=1, changed=True
            )
            assert result == {**room, "name": "更名", "revision": rev + 1, "archived": rev == 1}
            await host.request(action, body, path=item, room_id=key, error="REVISION_CONFLICT")
        assert await host.request("room_create", args, path=path) == room


async def test_default_branch_and_exit_keep_the_member_record(host, sample, core):
    expected = {
        "room_id": sample.room,
        "agent_id": sample.agent,
        "default_branch_id": sample.branch,
        "active": True,
        "revision": 1,
    }
    branch, _ = core.contexts.create_branch(sample.agent, "分支", "new")
    async with host.running():
        assert await host.join() == expected
        await host.request(
            "room_member_set_default_branch",
            {**sample.target, "branch_id": "0" * 32, "expected_revision": 1},
            calls=["room_branch_check"],
            error="BRANCH_NOT_FOUND",
        )
        changed = await host.request(
            "room_member_set_default_branch",
            {**sample.target, "branch_id": branch["branch_id"], "expected_revision": 1},
            calls=["room_branch_check"],
            changed=True,
            revision=1,
        )
        assert changed == {**expected, "default_branch_id": branch["branch_id"], "revision": 2}
        row = {
            "agent_id": sample.agent,
            "name": "registered",
            "archived": False,
            "active": True,
            "default_branch_id": branch["branch_id"],
        }
        assert await host.request("room_member_list", sample.scope) == {
            "items": [row],
            "next_cursor": None,
        }
        removed = await host.request(
            "room_member_remove",
            {**sample.target, "expected_revision": 2},
            changed=True,
            revision=1,
        )
        assert removed == {**changed, "active": False, "revision": 3}
        assert await host.request("room_member_list", sample.scope) == {
            "items": [],
            "next_cursor": None,
        }
        assert await host.request(
            "room_member_list", {**sample.scope, "include_removed": True}
        ) == {"items": [{**row, "active": False}], "next_cursor": None}
        assert host.rows("SELECT active,default_branch_id FROM room_members") == [
            (0, branch["branch_id"])
        ]


async def test_archived_attachment_after_reopen_and_cancelled_upload(host, sample):
    data = b"abc" * 12000
    async with host.running():
        for cancel in (True, False):
            token = await host.request("room_attachment_reserve", sample.scope, changed=True)
            assert set(token) == {"upload_token"}
            upload = await host.request(
                "room_attachment_begin", {**token, "filename": "说明.txt"}, changed=True
            )
            assert upload == {"upload_id": token["upload_token"]}
            await host.request(
                "room_attachment_append", {**upload, "data": "#"}, error="INVALID_ARGUMENT"
            )
            if cancel:
                assert await host.request("room_attachment_abort", upload, changed=True) == {}
                await host.request("room_attachment_finish", upload, error="NOT_FOUND")
                continue
            for offset in range(0, len(data), 32768):
                part = data[offset : offset + 32768]
                assert await host.request(
                    "room_attachment_append",
                    {**upload, "data": b64encode(part).decode()},
                    changed=True,
                ) == {"size": offset + len(part)}
            assert host.rows("SELECT COUNT(*) FROM room_attachments") == [(0,)]
            record = await host.request("room_attachment_finish", upload, changed=True)
            assert record == {
                "attachment_id": token["upload_token"],
                "filename": "说明.txt",
                "mime": "application/octet-stream",
                "size": len(data),
            }
        await host.request(
            "room_archive", {**sample.scope, "expected_revision": 0}, changed=True, revision=1
        )
    async with host.running():
        assert host.rows("SELECT room_id,size FROM room_attachments") == [(sample.room, len(data))]
        request = {**sample.scope, "attachment_id": record["attachment_id"]}
        await host.request(
            "room_attachment_read", {**request, "room_id": sample.other}, error="NOT_FOUND"
        )
        await host.request("room_attachment_reserve", sample.scope, error="ROOM_READ_ONLY")
        for offset, next_offset in ((0, 32768), (32768, None)):
            part = await host.request("room_attachment_read", {**request, "offset": offset})
            assert b64decode(part.pop("data"), validate=True) == data[offset:next_offset]
            assert part == {**record, "offset": offset, "next_offset": next_offset}
