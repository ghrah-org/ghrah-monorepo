import asyncio
import json
import sys
from pathlib import Path

import pytest
from aiohttp import web
from fixture_manifest import load_manifest
from ghrah.core import open_core
from ghrah_core.agent_management import ACTIONS
from ghrah_kernel.client import RemoteError
from test_core_runtime import ROOT, _core_host

PATH = "/scheme/agent/default"
MESSAGES = "/scheme/message/default"
MESSAGE_ACTIONS = ["message_send", "message_get"]
CREATE = {
    "name": "问答",
    "request_id": "one",
    "model_endpoint": "demo",
    "system_prompt": "首次配置",
    "max_iterations": 5,
    "communication_timeout": 10,
    "abilities": [
        {
            "package": "ghrah.core",
            "version": "0.1.0",
            "member": "conversation",
            "kind": "operation",
        },
        {
            "package": "ghrah.core",
            "version": "0.1.0",
            "member": "branch_info",
            "kind": "operation",
            "default_binding": "info",
        },
    ],
}


def _distribution(
    tmp_path,
    url,
    *,
    operator_extra=(),
    responder_actions=None,
    core_settings="",
    managed_reader=False,
):
    callers = tmp_path / "callers.toml"
    operator = "managed_reader_fixture" if managed_reader else "core_executor_fixture"
    callers.write_text(
        'schema = 1\nid = "callers"\nversion = "0.1.0"\n[build]\n'
        + "".join(
            f"""
[providers.{name}]
module = "{module}"
provider = "{name}"
kind = "operator"
[providers.{name}.schemes.echo]
contract = "ghrah.test.echo/v1"
actions = ["execute"]
"""
            for name, module in (("operator", operator), ("responder", "core_executor_fixture"))
        )
    )
    if managed_reader:
        with callers.open("a") as config:
            config.write("""
[providers.operator.schemes.lifecycle]
contract = "ghrah.service-lifecycle/v1"
actions = ["publish"]
""")
    components = [
        str(ROOT / entry)
        for entry in ("ghrah-kernel/component.toml", "ghrah-core/core-management.toml")
    ]
    grants = [
        *ACTIONS,
        *MESSAGE_ACTIONS,
        *operator_extra,
        "room_message_append",
        "message_commit_managed",
        "ability_grant",
        "ability_bind",
        "admit",
    ]
    if responder_actions is None:
        responder_actions = [*ACTIONS, *MESSAGE_ACTIONS]
    manifest = tmp_path / "agents.toml"
    manifest.write_text(f"""
schema = 1
version = "test-agents"
services = ["names", "core-abilities"]
components = {json.dumps([*components, str(callers)])}
[ready_dependencies]
core-abilities = ["names"]
[settings.core-abilities]
data_dir = {json.dumps(str(tmp_path / "core"))}
model_url = {json.dumps(url)}
model_name = "demo"
{core_settings}
[[access]]
subject = "operator"
resource = "core-abilities"
actions = {json.dumps(grants)}
[[access]]
subject = "responder"
resource = "core-abilities"
actions = {json.dumps(responder_actions)}
""")
    return load_manifest(manifest)


async def _reject(client, handle, action, params, code):
    with pytest.raises(RemoteError) as error:
        await client.call(handle, action, params)
    assert error.value.code == code


async def test_generic_management_without_project_or_subject(tmp_path):
    distribution = _distribution(tmp_path, "http://127.0.0.1:1/unused")
    async with _core_host(distribution) as (_, connect):
        caller = await connect("operator", "peer")
        peer = await connect("responder", "peer")
        handle = await caller.open(PATH)
        other = await peer.open(PATH)
        with pytest.raises(RemoteError):
            await caller.open(PATH, actions=["admit"])
        await _reject(peer, other, "agent_create", CREATE, "ACCESS_DENIED")
        await _reject(
            caller, handle, "agent_create", CREATE | {"principal": "x"}, "INVALID_ARGUMENT"
        )
        result = await caller.call(handle, "agent_create", CREATE)
        assert await caller.call(handle, "agent_create", CREATE) == result
        await _reject(
            caller, handle, "agent_create", CREATE | {"name": "变更"}, "IDEMPOTENCY_CONFLICT"
        )
        await _reject(
            caller, handle, "agent_create", CREATE | {"request_id": "two"}, "AGENT_NAME_CONFLICT"
        )
        target = {"agent_id": result["agent_id"]}
        assert (await peer.call(other, "agent_create", CREATE | {"abilities": []})) != result
        await _reject(peer, other, "agent_get", target, "AGENT_NOT_FOUND")
        before = await caller.call(handle, "agent_get", target)
        assert before["name"] == "问答" and before["default_branch_id"]
        assert not {"project_id", "template_id", "room_id"} & before.keys()
        config = dict(
            **target,
            expected_revision=0,
            model_endpoint="demo",
            system_prompt="二次配置",
            max_iterations=7,
            communication_timeout=13,
            model_options={"temperature": 0.4},
        )
        assert (await caller.call(handle, "agent_configure", config))["config_revision"] == 1
        await _reject(caller, handle, "agent_configure", config, "AGENT_CONFIG_CONFLICT")
        slots = dict(**target, expected_revision=0, configured_slots=2)
        await caller.call(handle, "agent_execution_configure", slots)
        await _reject(
            caller, handle, "agent_execution_configure", slots, "AGENT_EXECUTION_CONFLICT"
        )
        run = target | {"instance_id": "first"}
        start = run | {"expected_revision": 1}
        await _reject(
            caller, handle, "agent_start", start | {"expected_revision": 0}, "AGENT_CONFIG_CONFLICT"
        )
        assert await caller.call(handle, "agent_start", start) == run
        assert await caller.call(handle, "agent_start", start) == run
        status = await caller.call(handle, "agent_get", target)
        assert status["instance_id"] == "first" and status["turn_slots"] == 2
        assert status["max_iterations"] == 7 and status["communication_timeout"] == 13
        assert status["model_options"] == {"temperature": 0.4}
        branch = await caller.call(
            handle, "agent_branch_create", target | {"name": "新分支", "request_id": "branch"}
        )
        for branch_id, prompt in (
            (before["default_branch_id"], "首次配置"),
            (branch["branch_id"], "二次配置"),
        ):
            state = await caller.call(
                handle, "agent_branch_configuration", target | {"branch_id": branch_id}
            )
            assert state["configuration"]["system_prompt"] == prompt
        assert state["configuration"]["max_iterations"] == 7
        assert state["configuration"]["communication_timeout"] == 13
        address = target | {"branch_id": branch["branch_id"]}
        await _reject(peer, other, "agent_branch_configuration", address, "AGENT_NOT_FOUND")
        await _reject(
            caller,
            handle,
            "agent_branch_configure",
            address
            | {
                "expected_head": state["head_node_id"],
                "request_id": "policy",
                "configuration": state["configuration"] | {"tool_mode": "text_only"},
            },
            "ACCESS_DENIED",
        )
        assert await caller.call(handle, "agent_stop", run) == run
        assert await caller.call(handle, "agent_stop", run) == run
        await _reject(caller, handle, "agent_start", start, "STALE_AGENT_RUN")
        await caller.call(handle, "agent_start", start | {"instance_id": "second"})
        await _reject(caller, handle, "agent_stop", run, "STALE_AGENT_RUN")
        await caller.call(handle, "agent_retire", target | {"finish": False})
        await _reject(caller, handle, "agent_retire", target | {"finish": True}, "AGENT_BUSY")
        await caller.call(handle, "agent_stop", target | {"instance_id": "second"})
        await caller.call(handle, "agent_retire", target | {"finish": True})
        assert (await caller.call(handle, "agent_get", target))["retirement_state"] == "retired"
        await _reject(caller, handle, "agent_start", start, "AGENT_RETIRED")


async def test_turn_controls_are_owned_agent_actions_without_subject(tmp_path):
    entered = asyncio.Queue()

    async def model(request):
        await request.json()
        entered.put_nowait(True)
        await asyncio.Event().wait()

    app = web.Application()
    app.router.add_post("/chat", model)
    server = web.AppRunner(app, handler_cancellation=True)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        distribution = _distribution(tmp_path, f"http://127.0.0.1:{server.addresses[0][1]}/chat")
        async with _core_host(distribution) as (_, connect):
            caller = await connect("operator", "peer")
            peer = await connect("responder", "peer")
            handle = await caller.open(PATH)
            other = await peer.open(PATH)
            created = await caller.call(handle, "agent_create", CREATE)
            agent = {"agent_id": created["agent_id"]}
            status = await caller.call(handle, "agent_get", agent)
            branch = agent | {"branch_id": status["default_branch_id"]}

            async def current():
                return await caller.call(handle, "agent_turn_pause", branch)

            assert await current() == {"state": "idle", "changed": False}
            await _reject(
                caller, handle, "agent_turn_pause", branch | {"room_id": "x"}, "INVALID_ARGUMENT"
            )
            await _reject(caller, handle, "agent_turn_abort", branch, "INVALID_ARGUMENT")
            await caller.call(
                handle, "agent_start", agent | {"instance_id": "run", "expected_revision": 0}
            )
            messages = await caller.open(MESSAGES)
            await caller.call(
                messages,
                "message_send",
                {
                    "client_request_id": "request",
                    "targets": [branch],
                    "blocks": [{"type": "text", "text": "等待控制"}],
                },
            )
            await asyncio.wait_for(entered.get(), 5)
            first = await current()
            assert first["state"] == "processing" and not first["changed"]
            assert "room_id" not in first and "project_id" not in first
            current_config = await caller.call(handle, "agent_branch_configuration", branch)
            await caller.call(
                handle,
                "agent_branch_configure",
                branch
                | {
                    "request_id": "pending",
                    "expected_head": current_config["head_node_id"],
                    "configuration": current_config["configuration"]
                    | {"system_prompt": "下次生效"},
                },
            )
            pending = await caller.call(handle, "agent_branch_configuration", branch)
            assert pending["configuration"] == current_config["configuration"]
            assert pending["pending_configuration"]["system_prompt"] == "下次生效"
            assert pending["pending_tools"] == current_config["tools"]

            def target(turn, key):
                fields = ("turn_id", "delivery_id", "generation", "instance_id")
                return branch | {k: turn[k] for k in fields} | {"request_id": key}

            pause = target(first, "pause") | {"mode": "hard"}
            for name in ("pause", "resume", "abort"):
                await _reject(
                    peer, other, f"agent_turn_{name}", target(first, name), "AGENT_NOT_FOUND"
                )
            await _reject(
                caller,
                handle,
                "agent_turn_pause",
                pause | {"delivery_id": "other"},
                "TURN_NOT_FOUND",
            )
            await _reject(
                caller, handle, "agent_turn_pause", pause | {"mode": "abort"}, "INVALID_ARGUMENT"
            )
            result = await caller.call(handle, "agent_turn_pause", pause)
            assert result["changed"] and "room_id" not in result
            async with asyncio.timeout(5):
                while (paused := await current())["state"] != "paused":
                    await asyncio.sleep(0.01)
            assert not (await caller.call(handle, "agent_turn_pause", pause))["changed"]
            resume = target(paused, "resume")
            assert (await caller.call(handle, "agent_turn_resume", resume))["changed"]
            await asyncio.wait_for(entered.get(), 5)
            running = await current()
            assert running["turn_id"] == first["turn_id"]
            assert running["generation"] > first["generation"]
            await _reject(
                caller, handle, "agent_turn_abort", target(first, "old"), "STALE_DELIVERY"
            )
            abort = target(running, "abort")
            final = await caller.call(handle, "agent_turn_abort", abort)
            assert final["state"] == "interrupted" and final["error"] == "TURN_ABORTED"
            assert not (await caller.call(handle, "agent_turn_abort", abort))["changed"]
            assert await current() == {"state": "idle", "changed": False}
            assert (await caller.call(handle, "agent_get", agent))["instance_id"] == "run"
    finally:
        await server.cleanup()


async def test_managed_core_consumes_pending_turn_after_restart_without_subject(tmp_path):
    requests = []

    async def model(request):
        requests.append(await request.json())
        return web.json_response({"choices": [{"message": {"content": "已完成"}}]})

    app = web.Application()
    app.router.add_post("/chat", model)
    server = web.AppRunner(app)
    await server.setup()
    database = tmp_path / "core/core.sqlite3"
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        distribution = _distribution(tmp_path, f"http://127.0.0.1:{server.addresses[0][1]}/chat")
        async with _core_host(distribution) as (_, connect):
            caller = await connect("operator", "peer")
            handle = await caller.open(PATH)
            result = await caller.call(handle, "agent_create", CREATE)
            agent = result["agent_id"]
            status = await caller.call(handle, "agent_get", {"agent_id": agent})
            branch = {"agent_id": agent, "branch_id": status["default_branch_id"]}
            state = await caller.call(handle, "agent_branch_configuration", branch)
            change = {
                **branch,
                "expected_head": state["head_node_id"],
                "request_id": "reconfigure",
                "configuration": state["configuration"]
                | {"system_prompt": "指定分支配置", "model_options": {"temperature": 0.3}},
            }
            updated = await caller.call(handle, "agent_branch_configure", change)
            assert await caller.call(handle, "agent_branch_configure", change) == updated
            await _reject(
                caller,
                handle,
                "agent_branch_configure",
                change | {"request_id": "stale"},
                "BRANCH_HEAD_CONFLICT",
            )
            messages = await caller.open(MESSAGES)
            payload = {
                "client_request_id": "request",
                "targets": [branch],
                "blocks": [{"type": "text", "text": "你好" * 600}],
            }
            receipt = await caller.call(messages, "message_send", payload)
            assert receipt["created"] and receipt["deliveries"][0]["state"] == "pending"
            query = {"message_id": receipt["message_id"]}
            for index in range(4):
                extra = payload | {"purpose": "supplement", "client_request_id": f"extra-{index}"}
                await caller.call(messages, "message_send", extra)
        async with _core_host(distribution) as (_, connect):
            caller = await connect("operator", "peer")
            handle = await caller.open(PATH)
            assert await caller.call(handle, "agent_create", CREATE) == result
            messages = await caller.open(MESSAGES)
            replay = await caller.call(messages, "message_send", payload)
            assert replay == receipt | {"created": False}
            await caller.call(
                handle,
                "agent_start",
                {"agent_id": agent, "instance_id": "run", "expected_revision": 0},
            )
            async with asyncio.timeout(5):
                while True:
                    response = await caller.call(messages, "message_get", query)
                    turn = response.get("turn") or response["delivery"]
                    if turn["state"] == "completed":
                        break
                    await asyncio.sleep(0.01)
            assert receipt["deliveries"][0]["turn_id"] is None and turn["turn_id"]
            assert turn["delivery_id"] == receipt["deliveries"][0]["delivery_id"]
            by_turn = {"turn_id": turn["turn_id"]}
            assert await caller.call(messages, "message_get", by_turn) == response
            for bad in (
                {"turn_id": ""},
                {"turn_id": 1},
                by_turn | query,
                by_turn | {"delivery_id": turn["delivery_id"]},
                by_turn | {"principal": "operator"},
            ):
                await _reject(caller, messages, "message_get", bad, "INVALID_ARGUMENT")
            peer = await connect("responder", "peer")
            other = await peer.open(MESSAGES)
            await _reject(peer, other, "message_get", by_turn, "MESSAGE_NOT_FOUND")
            history = await caller.call(handle, "agent_history_events", {"agent_id": agent})
            fixed = branch | {"through": history["through"]}

            async def read_pages(action, query):
                fragments = []
                offset = 0
                while offset is not None:
                    page = await caller.call(handle, action, query | {"offset": offset})
                    assert page["through"] == fixed["through"] and page["offset"] == offset
                    fragments.append(page["json_fragment"])
                    offset = page["next_offset"]
                assert len(fragments) > 1
                return json.loads("".join(fragments))

            await _reject(
                caller,
                handle,
                "agent_history_state",
                branch | {"offset": 16000},
                "INVALID_ARGUMENT",
            )
            snapshot = await read_pages("agent_history_state", fixed)
            assert snapshot["state"]["assembly"]["system_prompt"] == "指定分支配置"
            scope = fixed | {"turn_id": turn["turn_id"]}
            progress = await caller.call(handle, "agent_history_turn", scope)
            assert len(progress["consumptions"]) == 5
            assert progress["consumptions"][0]["delivery_id"] == turn["delivery_id"]
            request = await read_pages("agent_history_iteration", scope | {"iteration": 0})
            assert request["inputs"][-1]["text"] == payload["blocks"][0]["text"]
            assert request["inputs"][0]["text"] == "指定分支配置"
            assert request["request_id"] == progress["iterations"][0]["request_id"]
            assert turn["blocks"] == payload["blocks"]
            assert turn["reply"]["text"] == "已完成"
            assert not {"room_id", "project_id"} & turn.keys()
    finally:
        await server.cleanup()
    assert len(requests) == 1
    assert requests[0]["messages"][0]["content"] == "指定分支配置"
    assert requests[0]["temperature"] == 0.3
    assert requests[0]["tools"][0]["function"]["name"] == "info"
    with open_core(database) as core:
        assert core.messages.turn(agent, turn["turn_id"]).reply.text == "已完成"
        assert core.agents.get(agent).instance_id is None


@pytest.mark.skipif(sys.platform != "linux", reason="共享结果依赖 Linux memfd")
async def test_large_branch_tools_and_message_receipt(tmp_path, monkeypatch):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", "0")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    dist = _distribution(tmp_path, "http://127.0.0.1:1/unused", managed_reader=True)
    async with _core_host(dist) as (manager, _):
        # 只有受管进程可以协商共享结果。读取和完整性断言在 publish 中执行。
        await manager.start("operator")
        assert manager.runtime_status()["operator"]["phase"] == "ready"


async def test_external_message_batch_is_atomic_and_scoped_to_caller(tmp_path):
    distribution = _distribution(tmp_path, "http://127.0.0.1:1/unused")
    async with _core_host(distribution) as (_, connect):
        caller = await connect("operator", "peer")
        peer = await connect("responder", "peer")
        messages = await caller.open(MESSAGES)
        other = await peer.open(MESSAGES)
        for action in ("room_message_append", "message_commit_managed"):
            with pytest.raises(RemoteError):
                await caller.open(MESSAGES, actions=[action])

        async def create(client, name):
            handle = await client.open(PATH)
            agent = await client.call(handle, "agent_create", {"name": name, "request_id": name})
            target = {"agent_id": agent["agent_id"]}
            status = await client.call(handle, "agent_get", target)
            return target | {"branch_id": status["default_branch_id"]}

        first = await create(caller, "first")
        second = await create(caller, "second")
        foreign = await create(peer, "first")
        payload = {
            "client_request_id": "shared",
            "targets": [first, second],
            "text": "通知",
            "kind": "notification",
        }
        for invalid, code in (
            ({"sender_id": "forged"}, "INVALID_ARGUMENT"),
            ({"targets": [first, foreign]}, "AGENT_NOT_FOUND"),
            ({"targets": [first, second | {"branch_id": first["branch_id"]}]}, "BRANCH_NOT_FOUND"),
            ({"targets": [first, first]}, "INVALID_ARGUMENT"),
            ({"kind": "response"}, "INVALID_ARGUMENT"),
            (
                {"text": "", "blocks": [{"type": "file", "attachment_id": "a" * 32}]},
                "INVALID_ARGUMENT",
            ),
        ):
            await _reject(caller, messages, "message_send", payload | invalid, code)
        sent = await caller.call(messages, "message_send", payload)
        assert sent["created"] and len(sent["deliveries"]) == 2
        assert [d["agent_id"] for d in sent["deliveries"]] == [
            first["agent_id"],
            second["agent_id"],
        ]
        for change in ({"targets": [second, first]}, {"kind": "request"}, {"text": "已修改"}):
            await _reject(
                caller, messages, "message_send", payload | change, "IDEMPOTENCY_CONFLICT"
            )
        lookup = {"message_id": sent["message_id"]}
        batch = await caller.call(messages, "message_get", lookup)
        assert "turn" not in batch and batch["deliveries"] == sent["deliveries"]
        delivery = sent["deliveries"][1]
        single = await caller.call(
            messages, "message_get", lookup | {"delivery_id": delivery["delivery_id"]}
        )
        assert "turn" not in single
        assert single["delivery"]["turn_id"] is delivery["turn_id"] is None
        peer_agent = await peer.open(PATH)
        await _reject(
            peer,
            peer_agent,
            "agent_history_events",
            {"agent_id": first["agent_id"]},
            "AGENT_NOT_FOUND",
        )
        await _reject(peer, other, "message_get", lookup, "MESSAGE_NOT_FOUND")
        own = await peer.call(other, "message_send", payload | {"targets": [foreign]})
        assert own["created"] and own["message_id"] != sent["message_id"]
