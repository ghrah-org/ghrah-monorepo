"""独立受托读写包通过 Core 管理端启用，Room 用户只决定单次调用。"""

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import asdict

from aiohttp import web
from ghrah.legacy.ability.system_entries import EXECUTE_TOOL
from ghrah_kernel.integration.identity import Subject
from project_execution_fixture import ROOT, model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state
from test_project_managed_tools import _function, _reply

_AGENT = "project/project-agent-"
_RESPOND = "/api/project-room/respond"
_API = "/api/core/ability/"
_PACKAGE = {"package": "lab.metrics", "version": "1.1.0"}
_SAVE = {**_PACKAGE, "member": "save"}
_OWNER = Subject("ghrah", "metrics", "service").ref


def _with_metrics(manifest, records):
    component = manifest.with_name("metrics.toml")
    component.write_text("""
schema = 1
id = "metrics"
version = "1.1.0"
[build]
[providers.metrics]
module = "metrics_host_fixture"
provider = "executor"
kind = "executor"
requires_ready = ["names"]
[providers.metrics.schemes.metrics]
contract = "demo.metrics/v1"
actions = ["execute", "plan"]
[providers.metrics.schemes.lifecycle]
contract = "ghrah.service-lifecycle/v1"
actions = ["publish_executor"]
[providers.metrics.bindings.metrics]
path = "/scheme/lab/metrics"
scheme = "metrics"
scope = "system"
namespace = "system"
""")
    source = manifest.read_text().replace("services = [", 'services = ["metrics",')
    source = source.replace("components = [", 'components = ["metrics.toml",')
    manifest.write_text(
        source
        + f"""
[settings.core-abilities.executors.metrics]
path = "/scheme/lab/metrics"
contract = "demo.metrics/v1"
delegation = {{ packages = ["lab.metrics"] }}
[settings.metrics]
executor_target = "core-abilities"
records_db = {json.dumps(str(records))}
[[access]]
subject = "metrics"
resource = "core-abilities"
actions = ["declare_ability", "register_executor"]
[[access]]
subject = "core-abilities"
resource = "metrics"
actions = ["execute", "plan"]
"""
    )


async def test_delegated_mixed_package_in_project_room(tmp_path, monkeypatch):
    modules = [ROOT / "ghrah-service-manager/tests", *ROOT.glob("ghrah-*/src")]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(map(str, modules)))
    database = tmp_path / "core/core.sqlite3"
    records = tmp_path / "metrics.db"
    observed = {}
    runtime = {}

    def stored():
        with closing(sqlite3.connect(records)) as db:
            return db.execute("SELECT text, writes FROM records").fetchall()

    def tool(key):
        args = {"text": key}
        name = "measure" if key == "measure" else "save"
        if key not in ("measure", "first", "ordinary", "again"):
            args["request_reason"] = "申请更新统计结果"
        if key in ("approved", "changed", "blocked"):
            name = EXECUTE_TOOL.member
            args = {"ref": _SAVE, "arguments": args}
        return _reply(calls=[_function(key, name, json.dumps(args))])

    async def infer(request):
        last = (await request.json())["messages"][-1]
        if last["role"] == "tool":
            key = last["tool_call_id"]
            observed[key] = json.loads(last["content"])
            if key == "ordinary":
                return tool("approved")
            return _reply(text="完成")
        return tool(last["content"])

    async def send(key, *, wait=False):
        receipt = await call(
            "/api/project-room/messages", {**scope, "client_request_id": key, "text": key}
        )
        turn = await _wait_delivery(database, receipt["deliveries"][0]["delivery_id"])
        await _wait_state(database, turn, "paused" if wait else "completed")
        if not wait:
            return observed[key]
        transcript = await call(
            "/api/project-room/transcript",
            {"room_id": room.room_id, "project_id": room.project_id},
        )
        row = next(row for row in transcript["turns"] if row["turn_id"] == turn)
        prompt = row["human_input"]
        target = "approved" if key == "ordinary" else key
        assert prompt == {
            "request_id": prompt["request_id"],
            "expires_at": prompt["expires_at"],
            "kind": "operation_request",
            "principal": _OWNER,
            "operation": "lab.metrics@1.1.0/save",
            "effects": ["notes:write"],
            "target": f"本室统计记录 / {agent['agent_id']}",
            "impact": f"覆盖为 {target}",
            "reason": "覆盖已有记录需要确认",
            "request_reason": "申请更新统计结果",
        }
        return turn, {
            **scope,
            "request_id": prompt["request_id"],
            "kind": prompt["kind"],
            "answers": {"approve": True},
        }

    async def manage(enabled, effects_for=None):
        await call(
            _API + "ability-host-configure",
            {
                "principal": _OWNER,
                "contract": "demo.metrics/v1",
                "enabled": enabled,
                "effects_for": effects_for,
            },
        )

    async def executable(ref):
        return (await call(_API + "catalog-member", {"ref": ref}))["executable"]

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    server = web.AppRunner(app, handler_cancellation=True)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, server.addresses[0][1])
        _with_metrics(manifest, records)
        async with _edition(manifest, {}, runtime=runtime) as call:
            agent, ((room, _), (other, _)) = await _create_agent(call, None)
            scope = {**agent, "room_id": room.room_id}
            await call(_AGENT + "start", agent)
            catalog = await call(_API + "catalog-groups", {})
            host = next(h for h in catalog["hosts"] if h["principal"] == _OWNER)
            assert host["enabled"] and host["online"] and host["kind"] == "delegated"
            assert host["published"] == 2
            group = next(g for g in catalog["groups"] if g["full_name"] == "lab.metrics")
            (version,) = group["versions"]
            assert version["host"] == _OWNER
            assert version["effects"] == {"save": ["notes:write"]}
            assert not version["effects_enabled"]
            read = {**_PACKAGE, "member": "measure"}
            assert await executable(read) and not await executable(_SAVE)
            await manage(True, _PACKAGE)
            assert await executable(_SAVE)
            await manage(False)
            assert not await executable(read) and not await executable(_SAVE)
            await manage(True)
            for ref in (read, _SAVE, asdict(EXECUTE_TOOL)):
                await call(_AGENT + "ability-grant", {**agent, "ref": ref})
                if ref["package"] == "lab.metrics":
                    await call(
                        _AGENT + "ability-bind", {**agent, "ref": ref, "name": ref["member"]}
                    )
            pid = runtime["services"]["metrics"]["pid"]
            assert pid != runtime["services"]["core-abilities"]["pid"]
            assert await send("measure") == {"length": 7, "pid": pid}
            assert not stored()
            assert await send("first") == {"length": 5, "pid": pid}
            assert await send("blocked") == {
                "error": "ACCESS_DENIED",
                "effect": "none",
                "requestable": False,
                "reason": "此记录禁止写入",
            }
            turn, approval = await send("ordinary", wait=True)
            assert observed["ordinary"] == {
                "error": "ACCESS_DENIED",
                "effect": "none",
                "requestable": True,
                "reason": "覆盖已有记录需要确认",
            }
            assert stored() == [("first", 1)]
            await call(_RESPOND, {**approval, "room_id": other.room_id}, expected_error="NOT_FOUND")
            await call(_AGENT + "stop", agent)

        async with _edition(manifest, {}, runtime=runtime) as call:
            assert await executable(_SAVE)
            await call(_RESPOND, approval)
            await call(_AGENT + "start", agent)
            await _wait_state(database, turn, "completed")
            assert observed["approved"] == {
                "length": 8,
                "pid": runtime["services"]["metrics"]["pid"],
            }
            await call(_RESPOND, approval)
            assert await send("again") == observed["ordinary"]
            assert stored() == [("approved", 2)]
            turn, response = await send("reject", wait=True)
            await call(_RESPOND, {**response, "answers": {"approve": False}})
            await _wait_state(database, turn, "completed")
            assert observed["reject"]["error"] == "APPROVAL_DENIED"
            turn, response = await send("expired", wait=True)
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("UPDATE human_input_requests SET expires_at=1 WHERE turn_id=?", (turn,))
            await _wait_state(database, turn, "completed")
            assert observed["expired"]["error"] == "APPROVAL_EXPIRED"
            assert stored() == [("approved", 2)]
            turn, response = await send("changed", wait=True)
            with closing(sqlite3.connect(records)) as db, db:
                db.execute("UPDATE records SET version='replacement'")
            await call(_RESPOND, response)
            await _wait_state(database, turn, "completed")
            assert observed["changed"]["error"] == "OPERATION_PLAN_CHANGED"
            assert stored() == [("approved", 2)]
            turn, response = await send("lost", wait=True)
            await call(_RESPOND, response)
            await _wait_state(database, turn, "completed")
            assert observed["lost"] == {"error": "TOOL_EFFECT_UNKNOWN", "effect": "unknown"}
            assert stored() == [("lost", 3)]
            turn, response = await send("revoked", wait=True)
            await manage(False, _PACKAGE)
            await call(_RESPOND, response)
            await _wait_state(database, turn, "completed")
            assert observed["revoked"]["error"] in ("ABILITY_DENIED", "TOOL_UNAVAILABLE")
            assert stored() == [("lost", 3)]
            assert await executable(read) and not await executable(_SAVE)
    finally:
        await server.cleanup()
