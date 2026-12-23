"""在真实管理 HTTP 上验证超帧模板与模型上下文。"""

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientSession, web
from ghrah.legacy.ability.records import encode_payload_json
from ghrah.legacy.persistence.payload_files import saved_limit
from ghrah_kernel.provider import ProviderFault
from ghrah_kernel.rpc_requests import RequestError
from ghrah_subject.project_agents import ProjectAgents
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state
from test_project_input_limits import _AGENT, _READ, _SEND, _project, _reply
from test_project_managed_tools import _function
from test_project_workspace_write import _REF, _RESPOND, _WORKSPACE

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd")


@pytest.mark.parametrize("size", [40_000, 80_000])
async def test_large_template_list_and_archive_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    """列表、历史只传摘要，创建使用原修订，归档及点查交付完整结果。"""
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", "0")
    async with _edition(model_edition(tmp_path, 1), {}) as call:
        text = "a" * size
        path = "agent-templates/"
        create = {
            "request_id": "large-template",
            "config": {
                "metadata": {"namespace": "demo", "name": "writer"},
                "prompt": {"system_prompt": text},
            },
        }
        first = await call(path + "create", create)
        ref = {"template_id": first["template_id"]}
        assert (await call(path + "get", ref))["prompt"]["system_prompt"] == text
        latest = "新" + text
        changed = await call(
            path + "update",
            {**ref, "expected_revision": 1, "config": {"prompt": {"system_prompt": latest}}},
        )
        assert changed["revision"] == 2
        for action, args, expected in [("list", {}, [2]), ("revisions", ref, [2, 1])]:
            page = await call(path + action, args)
            assert [row["revision"] for row in page["items"]] == expected
            assert page["next_cursor"] is None
            assert all("prompt" not in row for row in page["items"])
        project = await call("project/project-create", {"request_id": "p", "name": "项目"})
        agent = await call(
            _AGENT + "create",
            {
                **ref,
                "project_id": project["project_id"],
                "template_revision": 1,
                "name": "历史修订",
                "request_id": "a",
                "abilities": [],
            },
        )
        detail = await call(
            _AGENT + "get", {"project_id": project["project_id"], "agent_id": agent["agent_id"]}
        )
        assert detail["core"]["system_prompt"] == text
        archive = {**ref, "expected_revision": 2}
        receipt = await call(path + "archive", archive)
        assert receipt["archived_at"] and receipt["prompt"]["system_prompt"] == latest
        assert await call(path + "archive", archive) == receipt
        saved = await call(path + "get", ref)
        assert saved["archived_at"] and saved["revision"] == 2
        assert saved == receipt
        assert (await call(path + "get", {**ref, "revision": 1}))["prompt"]["system_prompt"] == text
        assert await call(path + "create", create) == first
        with closing(sqlite3.connect(tmp_path / "subject/project.sqlite3")) as db:
            assert db.execute(
                "SELECT agent_id, template_revision FROM project_agents"
            ).fetchall() == [(agent["agent_id"], 1)]
            assert db.execute(
                "SELECT revision FROM agent_templates WHERE template_id=? "
                "AND archived_at IS NOT NULL ORDER BY revision",
                (ref["template_id"],),
            ).fetchall() == [(1,), (2,)]
        with closing(sqlite3.connect(tmp_path / "core/core.sqlite3")) as db:
            assert db.execute("SELECT agent_id FROM agent_creations").fetchall() == [
                (agent["agent_id"],)
            ]


async def test_template_writes_without_large_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """在重启前写入大模板，重启关闭映射后小请求不能提交不可交付的变更。"""
    manifest = model_edition(tmp_path, 1)
    path = "agent-templates/"
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", "0")
    async with _edition(manifest, {}) as call:
        first = await call(
            path + "create",
            {
                "request_id": "original",
                "config": {
                    "metadata": {"namespace": "test", "name": "large"},
                    "prompt": {"system_prompt": "a" * 80_000},
                },
            },
        )
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "0")
    ref = {"template_id": first["template_id"], "expected_revision": 1}
    runtime = {}
    async with _edition(manifest, {}, runtime=runtime) as call:
        base = runtime["services"]["observer"]["details"]["observer_url"]
        async with ClientSession(base_url=base + "/api/subject/agent-templates/") as session:
            for action, body in [
                ("update", {**ref, "config": {"title": "改名"}}),
                ("archive", ref),
            ]:
                async with session.post(action, json=body) as response:
                    error = await response.json()
                    assert response.status == 413, error
                    assert error["error"] == "MESSAGE_TOO_LARGE"
                    assert error["effect"] == "PROVIDER_REPORTED_NO_EFFECT"
        assert (await call(path + "list", {}))["items"][0]["revision"] == 1
        too_large = await call(
            path + "create",
            {
                "request_id": "oversize",
                "config": {
                    "metadata": {"namespace": "test", "name": "another"},
                    "prompt": {"system_prompt": "a" * 80_000},
                },
            },
            expected_error="TOO_LARGE",
        )
        assert too_large["effect"] == "NOT_DISPATCHED"
        with closing(sqlite3.connect(tmp_path / "subject/project.sqlite3")) as db:
            assert db.execute(
                "SELECT revision, is_latest, archived_at FROM agent_templates"
            ).fetchall() == [(1, 1, None)]


async def test_large_template_summary_and_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """极端摘要、最大成员集合经过真实 HTTP 和共享映射传输。"""
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", "0")
    async with _edition(model_edition(tmp_path, 1), {}) as call:
        path = "agent-templates/"
        members = [
            {
                "namespace": "test",
                "name": "sample",
                "type": "operation",
                "member": "test.sample." + "b" * 110 + f"{i:03}",
                "version": "1.0.0",
            }
            for i in range(300)
        ]
        tags = [str(i).zfill(2) + chr(1) * 126 for i in range(48)]
        metadata = dict(namespace="a" * 100, name="b" * 100, title=chr(1) * 160, tags=tags)
        first = await call(
            path + "create",
            {
                "request_id": "max",
                "config": {
                    "metadata": metadata,
                    "available_members": members,
                },
            },
        )
        ref = {"template_id": first["template_id"]}
        await call(
            path + "update", {**ref, "expected_revision": 1, "config": {"title": chr(2) * 160}}
        )
        for action, args in [("list", {"include_history": True}), ("revisions", ref)]:
            page = await call(path + action, args)
            assert len(page["items"]) == 1 and page["items"][0]["metadata"]["tags"] == tags
            assert len(json.dumps(page, ensure_ascii=False).encode()) > 38000
            assert page["next_cursor"] == {**ref, "revision": 2}
            second = await call(path + action, {**args, "cursor": page["next_cursor"]})
            assert second["next_cursor"] is None and second["items"][0]["revision"] == 1
        receipt = await call(path + "archive", {**ref, "expected_revision": 2})
        assert receipt["available_members"] == first["available_members"]
        assert len(receipt["available_members"]) == 300


async def test_template_create_update_get_and_apply(tmp_path, monkeypatch):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")

    async def model(request):
        return _reply(text="OK")

    async with _project(tmp_path, model) as (call, agent, _, _db):
        path = "agent-templates/"
        config = {
            "metadata": {"namespace": "test", "name": "large"},
            "prompt": {"system_prompt": "a" * 17000},
        }
        first = await call(path + "create", {"request_id": "large", "config": config})
        scope = {"template_id": first["template_id"]}
        text = "长文本" * 30001
        updated = await call(
            path + "update",
            {**scope, "expected_revision": 1, "config": {"prompt": {"system_prompt": text}}},
        )
        assert updated["revision"] == 2
        assert (await call(path + "get", scope))["prompt"]["system_prompt"] == text
        assert (await call(path + "get", {**scope, "revision": 1}))["prompt"][
            "system_prompt"
        ] == config["prompt"]["system_prompt"]
        created = await call(
            _AGENT + "create",
            {
                **scope,
                "project_id": agent["project_id"],
                "name": "长模板",
                "request_id": "long-agent",
                "template_revision": 2,
            },
        )
        detail = await call(
            _AGENT + "get", {"project_id": agent["project_id"], "agent_id": created["agent_id"]}
        )
        assert detail["core"]["system_prompt"] == text


async def _configure(call, agent, room, branch, refs, percent=10):
    scope = {**agent, "room_id": room.room_id, "branch_id": branch.branch_id}
    for ref in refs:
        await call(_AGENT + "ability-grant", {**agent, "ref": ref})
        await call(_AGENT + "ability-bind", {**agent, "ref": ref, "name": ref["member"]})
    initial = await call(_AGENT + "branch-configuration", scope)
    options = dict(
        context_window_tokens=20000,
        max_output_tokens=2000,
        compaction_threshold=70,
        payload_fold_percent=percent,
    )
    await call(
        _AGENT + "branch-configure",
        {
            **scope,
            "request_id": "fold",
            "expected_head": initial["head_node_id"],
            "configuration": {
                **initial["configuration"],
                "model_options": options,
                "tool_mode": "override",
                "abilities": refs,
                "bindings": [{"name": ref["member"], "ref": ref} for ref in refs],
            },
        },
    )
    current = await call(_AGENT + "branch-configuration", scope)
    assert current["configuration"]["model_options"]["payload_fold_percent"] == percent
    return scope


async def _start_and_wait(call, scope, database):
    sent = await call(_SEND, {**scope, "client_request_id": "start", "text": "运行工具"})
    turn = await _wait_delivery(database, sent["deliveries"][0]["delivery_id"])
    await _wait_state(database, turn, "paused")
    transcript = await call(_READ, {key: scope[key] for key in ("project_id", "room_id")})
    request = transcript["turns"][0]["human_input"]
    return turn, {
        "project_id": scope["project_id"],
        "room_id": scope["room_id"],
        "agent_id": scope["agent_id"],
        "request_id": request["request_id"],
        "kind": request.get("kind", "ask"),
    }


@pytest.mark.parametrize(("size", "percent"), [(512, 10), (8000, 10), (512, 50), (100, 5)])
async def test_ask_reference_and_authorized_read(tmp_path, monkeypatch, size, percent):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    questions = [{"id": str(i), "kind": "text", "prompt": "请补充"} for i in range(3)]
    answers = [{"id": str(i), "text": "中" * size} for i in range(3)]
    observed = []

    async def model(request):
        messages = (await request.json())["messages"]
        last = messages[-1]
        if last["role"] != "tool":
            return _reply(calls=[_function("ask1", "ask", json.dumps({"questions": questions}))])
        value = json.loads(last["content"])
        observed.append(value)
        if len(observed) == 1 and isinstance(value["answers"], dict):
            return _reply(
                calls=[
                    _function(
                        "read1",
                        "read_payload",
                        json.dumps({"file_ref": value["answers"]["file_ref"], "limit": 80}),
                    )
                ]
            )
        return _reply(text="收到")

    async with _project(tmp_path, model) as (call, agent, rooms, database):
        scope = await _configure(
            call,
            agent,
            *rooms[0],
            [
                {"package": "ghrah.human_input", "version": "0.1.0", "member": "ask"},
                {"package": "ghrah.core", "version": "0.5.0", "member": "read_payload"},
            ],
            percent,
        )
        turn, params = await _start_and_wait(call, scope, database)
        for _ in range(2):
            await call(_RESPOND, {**params, "answers": answers})
        await call(
            _RESPOND,
            {**params, "answers": [{**v, "text": "变更"} for v in answers]},
            expected_error="IDEMPOTENCY_CONFLICT",
        )
        await _wait_state(database, turn, "completed")
        with closing(sqlite3.connect(database)) as db:
            assert saved_limit(db, turn, 1) == 120 * percent
        if percent == 50:
            assert observed[0]["answers"] == answers
            assert not list(database.parent.glob("core.sqlite3.payloads/*/*.json"))
            return
        ref = observed[0]["answers"]
        assert ref["bytes"] == len(encode_payload_json(answers).encode())
        assert observed[1] == {"text": encode_payload_json(answers)[:80], "next_offset": 80}
        files = list(database.parent.glob("core.sqlite3.payloads/*/*.json"))
        assert len(files) == 1 and files[0].name == ref["file_ref"]
        assert json.loads(files[0].read_bytes()) == answers
        with closing(sqlite3.connect(database)) as db:
            assert (
                json.loads(db.execute("SELECT response FROM human_input_requests").fetchone()[0])
                == ref
            )


async def test_write_full_arguments_and_fold_tool_history(tmp_path, monkeypatch):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    content = "开始" + "x" * 70000 + "末尾"
    args = {"file_path": "large.txt", "content": content}
    captured = []

    async def model(request):
        messages = (await request.json())["messages"]
        if messages[-1].get("content") == "核对历史":
            captured.append(messages)
            return _reply(text="核对完成")
        if messages[-1]["role"] != "tool":
            return _reply(calls=[_function("write1", "write_file", json.dumps(args))])
        captured.append(messages)
        if len(captured) == 1:
            return _reply(
                calls=[_function("read1", "read_file", json.dumps({"file_path": "large.txt"}))]
            )
        return _reply(text="已完成")

    app = web.Application()
    app.router.add_post("/v1/chat/completions", model)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, rooms = await _create_agent(call, workspace)
            current = await call(_WORKSPACE + "get", agent)
            await call(
                _WORKSPACE + "configure",
                {
                    **agent,
                    "expected_revision": current["revision"],
                    "override": current["override"],
                    "read_roots": [str(workspace)],
                    "write_roots": [str(workspace)],
                },
            )
            await call(_AGENT + "start", agent)
            scope = await _configure(
                call, agent, *rooms[0], [_REF, {**_REF, "member": "read_file"}]
            )
            turn, params = await _start_and_wait(call, scope, database)
            assert not (workspace / "large.txt").exists()
            await call(_RESPOND, {**params, "answers": {"approve": True}})
            await _wait_state(database, turn, "completed")
            assert (workspace / "large.txt").read_text() == content
            sent = await call(_SEND, {**scope, "client_request_id": "verify", "text": "核对历史"})
            follow = await _wait_delivery(database, sent["deliveries"][0]["delivery_id"])
            await _wait_state(database, follow, "completed")
            assert captured[2] == [
                *captured[1],
                {"role": "assistant", "content": "已完成"},
                {"role": "user", "content": "核对历史"},
            ]
            projected = json.loads(captured[0][-2]["tool_calls"][0]["function"]["arguments"])
            result = json.loads(captured[1][-1]["content"])
            with closing(sqlite3.connect(database)) as db:
                raw = db.execute(
                    "SELECT result FROM managed_tool_calls WHERE call_id='read1'"
                ).fetchone()[0]
            assert "开始" in json.loads(raw)["content"]
            for preview, original in ((projected, encode_payload_json(args)), (result, raw)):
                assert original.startswith(preview["head"]) and original.endswith(preview["tail"])
                assert len(encode_payload_json(preview).encode()) <= 1200
                (file,) = database.parent.glob("core.sqlite3.payloads/*/" + preview["file_ref"])
                assert file.read_text() == original
    finally:
        await runner.cleanup()


@pytest.mark.parametrize("invocation", [None, "submitted"])
async def test_project_request_effect(invocation):
    caller = AsyncMock()
    caller.open.return_value = "handle"
    caller.call.side_effect = RequestError("MAPPING_LIMIT", invocation)
    agents = ProjectAgents(AsyncMock(), AsyncMock(), caller, "/agent", AsyncMock(), AsyncMock())
    with pytest.raises(ProviderFault) as caught:
        await agents._core("agent_configure", {})
    assert caught.value.effect == ("UNKNOWN" if invocation else "NO_EFFECT")
    caller.close.assert_awaited_once_with("handle")
    if invocation:
        caller.rpc.exchange.assert_awaited_once_with({"op": "close", "reference": invocation})
    else:
        caller.rpc.exchange.assert_not_awaited()
