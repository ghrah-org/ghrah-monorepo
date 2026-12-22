"""真实 Project Agent 同一轮次使用两个同名 Operation 和已授权的 Skill。"""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from runpy import run_path

import yaml
from aiohttp import web
from ghrah.legacy.ability.package.lock import read_lock
from ghrah.legacy.ability.system_entries import SKILL_LOAD, SKILL_RUN, SKILL_SEARCH
from project_execution_fixture import ROOT, model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery
from test_project_managed_tools import _function, _reply

AGENT = "project/project-agent-"
LOCAL = {"package": "example.report", "version": "1.0.0", "member": "render"}
REMOTE = {**LOCAL, "package": "mcp.demo"}
SKILL = {**LOCAL, "member": "report-guide"}


def _packages(root):
    fixture = run_path(str(ROOT / "ghrah-core/tests/fixtures/install_ability.py"))
    folder = fixture["install_fixture"](root, LOCAL["version"], with_scripts=True)
    fixture["install_mcp_fixture"](root, timeout_ms=5000)
    digest = read_lock(folder.parent / "1.0.0.lock.yaml").package_digest
    snapshot = yaml.safe_load((root / "mcp/demo/1.0.0/ability.yaml").read_text())
    op = snapshot["members"]["operations"]["render"]

    async def endpoint(request):
        if request.method == "DELETE":
            return web.Response(status=204)
        msg = await request.json()
        if "id" not in msg:
            return web.Response(status=202)
        if msg["method"] == "initialize":
            result = {
                "protocolVersion": msg["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "demo", "version": "1"},
            }
        elif msg["method"] == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "render_document",
                        "inputSchema": op["input_schema"],
                        "outputSchema": op["output_schema"],
                        "annotations": {"readOnlyHint": True},
                    }
                ]
            }
        else:
            assert msg["method"] == "tools/call"
            assert msg["params"]["name"] == "render_document"
            value = msg["params"]["arguments"]["text"]
            result = {
                "content": [{"type": "text", "text": value}],
                "structuredContent": {"content": value},
            }
        return web.json_response({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    return digest, endpoint


async def test_installed_operations_and_skill_share_one_turn(tmp_path):
    digest, endpoint = _packages(tmp_path / "abilities")
    results = {}

    async def infer(request):
        body = await request.json()
        messages = body["messages"]
        assert "<bound_skills>" in messages[-1]["content"]
        assert "包内技能正文" in messages[-1]["content"]
        if messages[-2]["role"] == "tool":
            for item in messages:
                if item["role"] == "tool":
                    results[item["tool_call_id"]] = json.loads(item["content"])
            return _reply(text="完成")
        assert {tool["function"]["name"] for tool in body["tools"]} == {
            "local_render",
            "remote_render",
            "render",
            "render_2",
            "search_skills",
            "load_skill",
            "run_script",
        }
        return _reply(
            calls=[
                _function("native", "local_render", json.dumps({"text": "call-id"})),
                _function("remote", "remote_render", json.dumps({"text": "MCP"})),
                _function("find", "search_skills", "{}"),
                _function("guide", "load_skill", json.dumps({"ref": SKILL})),
                _function(
                    "script",
                    "run_script",
                    json.dumps({"ref": SKILL, "script": "render", "arguments": {"value": "ok"}}),
                ),
            ]
        )

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    app.router.add_route("*", "/mcp", endpoint)
    server = web.AppRunner(app)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        port = server.addresses[0][1]
        manifest = model_edition(tmp_path, port)
        with manifest.open("a") as stream:
            stream.write(f"""
[[settings.core-abilities.execution_trust.python_readonly]]
package = "example.report"
version = "1.0.0"
member = "render"
digest = "{digest}"
[[settings.core-abilities.execution_trust.skill_scripts]]
package = "example.report"
version = "1.0.0"
member = "report-guide"
script = "render"
digest = "{digest}"
[settings.core-abilities.mcp_servers.demo]
url = "http://127.0.0.1:{port}/mcp"
[settings.core-abilities.mcp_readonly]
demo = ["render_document"]
""")
        async with _edition(manifest, {}) as call:
            agent, ((room, _), _) = await _create_agent(call, None)
            for ref, name in (
                (LOCAL, "local_render"),
                (REMOTE, "remote_render"),
                (SKILL, None),
                (asdict(SKILL_SEARCH), None),
                (asdict(SKILL_LOAD), None),
                (asdict(SKILL_RUN), None),
            ):
                await call(AGENT + "ability-grant", {**agent, "ref": ref})
                if name:
                    await call(AGENT + "ability-bind", {**agent, "ref": ref, "name": name})
            await call(AGENT + "start", agent)
            response = await call(
                "/api/project-room/messages",
                {
                    **agent,
                    "room_id": room.room_id,
                    "client_request_id": "packages",
                    "text": "生成报告",
                },
            )
            db = tmp_path / "core/core.sqlite3"
            turn_id = await _wait_delivery(
                db, response["deliveries"][0]["delivery_id"], "completed"
            )
            assert results["native"] == {"text": "native"}
            assert results["remote"] == {"content": "MCP"}
            [item] = results["find"]["items"]
            assert item["ref"] == SKILL and item["in_load_scope"] and item["scripts"] == ["render"]
            assert "包内技能正文" in results["guide"]["content"]
            assert results["script"] == {"result": "ok", "secret": False}
            with closing(sqlite3.connect(db)) as con:
                rows = con.execute(
                    "SELECT call_id,result FROM managed_tool_calls WHERE turn_id=?", (turn_id,)
                ).fetchall()
            assert len(rows) == 5
            assert {k: json.loads(v) for k, v in rows} == results
    finally:
        await server.cleanup()
