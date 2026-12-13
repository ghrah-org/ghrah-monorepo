"""外部 Ability 通过自己的 Kernel 会话完成当前 Agent 的轮次。"""

import asyncio
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

from aiohttp import web
from core_executor_fixture import CONTRACT, FINISH
from fixture_manifest import load_manifest
from test_core_runtime import ROOT, _core_host


def _distribution(tmp_path, url):
    definition = tmp_path / "ability.yaml"
    definition.write_text("""
format: ghrah.ability-definition
schema_version: '1'
identity: {namespace: demo, name: finish, version: '0.1.0'}
title: Finish
description: End the current turn
members:
  operations:
    end_task:
      title: End task
      description: Finish my turn
      entry: operations/end_task.py
      effects: ["agent:turn_completion"]
      input_schema: {type: object, properties: {}, additionalProperties: false}
      output_schema:
        type: object
        properties: {pid: {type: integer}}
        required: [pid]
        additionalProperties: false
      execution: {mode: request, timeout_ms: 5000, cancellation: cooperative,
                  on_revoke: drain, retry: never}
""")
    component = tmp_path / "executor.toml"
    component.write_text(f"""
schema = 1
id = "finish"
version = "0.1.0"
[build]
[providers.finish-executor]
module = "core_executor_fixture"
provider = "executor"
kind = "executor"
requires_ready = ["core-abilities"]
[providers.finish-executor.schemes.echo]
contract = "{CONTRACT}"
actions = ["execute"]
[providers.finish-executor.schemes.lifecycle]
contract = "ghrah.service-lifecycle/v1"
actions = ["publish"]
[providers.finish-executor.bindings.echo]
path = "/scheme/test/finish"
scheme = "echo"
scope = "system"
namespace = "system"
[providers.operator]
module = "core_executor_fixture"
provider = "operator"
kind = "operator"
[providers.operator.schemes.echo]
contract = "{CONTRACT}"
actions = ["execute"]
""")
    components = [
        str(ROOT / "ghrah-kernel/component.toml"),
        str(ROOT / "ghrah-core/core-management.toml"),
        str(component),
    ]
    manifest = tmp_path / "finish.toml"
    manifest.write_text(f"""
schema = 1
version = "test-finish"
services = ["names", "core-abilities", "finish-executor"]
components = {json.dumps(components)}
[ready_dependencies]
core-abilities = ["names"]
[settings.core-abilities]
data_dir = {json.dumps(str(tmp_path / "core"))}
model_url = {json.dumps(url)}
model_name = "demo"
[settings.core-abilities.executors.finish-executor]
path = "/scheme/test/finish"
contract = "{CONTRACT}"
[[settings.core-abilities.executors.finish-executor.packages]]
package = "{FINISH.package}"
version = "{FINISH.version}"
definition = {json.dumps(str(definition))}
digest = "sha256:{hashlib.sha256(definition.read_bytes()).hexdigest()}"
readonly = []
turn_completion = ["end_task"]
[[access]]
subject = "finish-executor"
resource = "core-abilities"
actions = ["register_executor", "agent_turn_completion"]
[[access]]
subject = "core-abilities"
resource = "finish-executor"
actions = ["execute"]
[[access]]
subject = "operator"
resource = "core-abilities"
actions = ["agent_create", "agent_start", "agent_get", "ability_grant", "ability_bind",
           "message_send", "message_get"]
""")
    return load_manifest(manifest)


async def test_external_end_task_via_agent_scheme(tmp_path, monkeypatch):
    paths = [str(Path(__file__).parent), *[str(path) for path in ROOT.glob("ghrah-*/src")]]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
    requests = []

    async def model(request):
        requests.append(await request.json())
        call = {
            "id": "finish",
            "type": "function",
            "function": {"name": "end_task", "arguments": "{}"},
        }
        return web.json_response({"choices": [{"message": {"tool_calls": [call]}}]})

    app = web.Application()
    app.router.add_post("/chat", model)
    server = web.AppRunner(app)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        distribution = _distribution(tmp_path, f"http://127.0.0.1:{server.addresses[0][1]}/chat")
        async with _core_host(distribution) as (manager, connect):
            caller = await connect("operator", "peer")
            agents = await caller.open("/scheme/agent/default")
            messages = await caller.open("/scheme/message/default")
            ability = dict(**asdict(FINISH), kind="operation", default_binding="end_task")
            created = await caller.call(
                agents,
                "agent_create",
                {
                    "name": "worker",
                    "request_id": "create",
                    "model_endpoint": "demo",
                    "abilities": [ability],
                    "max_iterations": 3,
                },
            )
            agent = {"agent_id": created["agent_id"]}
            state = await caller.call(agents, "agent_get", agent)
            await caller.call(
                agents, "agent_start", dict(**agent, instance_id="run", expected_revision=0)
            )
            sent = await caller.call(
                messages,
                "message_send",
                {
                    "client_request_id": "request",
                    "targets": [agent | {"branch_id": state["default_branch_id"]}],
                    "blocks": [{"type": "text", "text": "完成本轮"}],
                },
            )
            async with asyncio.timeout(10):
                while True:
                    response = await caller.call(
                        messages, "message_get", {"message_id": sent["message_id"]}
                    )
                    turn = response.get("turn") or response["delivery"]
                    if turn["state"] in ("completed", "aborted", "failed"):
                        break
                    await asyncio.sleep(0.02)
            assert turn["state"] == "completed", turn
            assert turn["reply"]["text"] == "外部完成"
            assert (await caller.call(agents, "agent_get", agent))["instance_id"] == "run"
            pid = manager.runtime_status()["finish-executor"]["pid"]
            assert pid != manager.runtime_status()["core-abilities"]["pid"]
    finally:
        await server.cleanup()
    assert len(requests) == 1
    (tool,) = requests[0]["tools"]
    assert tool["function"]["name"] == "end_task"
    assert tool["function"]["parameters"]["properties"] == {}
    with closing(sqlite3.connect(tmp_path / "core/core.sqlite3")) as db:
        (row,) = db.execute("SELECT state,ends_turn,result FROM managed_tool_calls").fetchall()
        assert row[:2] == ("returned", 1)
        assert json.loads(row[2]) == {"pid": pid}
