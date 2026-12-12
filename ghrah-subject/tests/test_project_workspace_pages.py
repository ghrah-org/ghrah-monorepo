import json
import sqlite3
from contextlib import closing

import pytest
from agentconf import AgentsConfig
from agentconf.models.capability_profile import CapabilityProfile
from aiohttp import web
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state
from test_project_managed_tools import _function, _reply

_AGENT = "project/project-agent-"
_WORKSPACE = "project/workspace-agent-"


@pytest.mark.parametrize("scenario", ["continue", "changed-file", "context-full"])
async def test_managed_room_continues_workspace_pages(tmp_path, scenario):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    note = workspace / "large.txt"
    first_line = b"HIT one" + (b"x" * 20000 if scenario == "context-full" else b"")
    note.write_bytes(first_line + b"\nHIT two\n" + b"x" * (1 << 20))
    queries = {
        "read_file": {"file_path": "large.txt", "limit": 1},
        "search_files": {"path": "large.txt", "pattern": "HIT", "max_results": 1},
    }
    pages = []
    requests = []

    async def infer(request):
        messages = (await request.json())["messages"]
        requests.append(messages[-1]["role"])
        if messages[-1]["role"] == "tool":
            results = {
                msg["tool_call_id"].rsplit("-", 1)[0]: json.loads(msg["content"])
                for msg in messages[-2:]
            }
            pages.append(results)
            if len(pages) == 2:
                return _reply(text="工具调用已结算")
            if scenario == "changed-file":
                note.write_text("replacement")

        calls = []
        for name, query in queries.items():
            args = dict(query)
            if pages:
                args["cursor"] = pages[0][name]["next_cursor"]
            calls.append(_function(f"{name}-{len(pages)}", name, json.dumps(args)))
        return _reply(calls=calls)

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    server = web.AppRunner(app)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, server.addresses[0][1])
        with AgentsConfig(tmp_path / "agentconf.db") as config:
            profile = config.catalog_create(
                CapabilityProfile(
                    model_key="local/workspace-budget",
                    display_name="Workspace 预算回归",
                    max_context_length=8192,
                    max_output_length=1024,
                )
            )
            endpoint = config.get_model_endpoint("fixture-model")
            config.update_model_endpoint(
                endpoint.name,
                expected_revision=endpoint.revision,
                capabilities_key=profile.model_key,
            )
        async with _edition(manifest, {}) as call:
            agent, ((room, _), _) = await _create_agent(call, workspace)
            current = await call(_WORKSPACE + "get", agent)
            await call(
                _WORKSPACE + "configure",
                {
                    **agent,
                    "expected_revision": current["revision"],
                    "override": None,
                    "read_roots": [str(workspace)],
                    "write_roots": [],
                },
            )
            for name in queries:
                ref = {"package": "ghrah.fs", "version": "0.2.0", "member": name}
                await call(_AGENT + "ability-grant", {**agent, "ref": ref})
                await call(_AGENT + "ability-bind", {**agent, "ref": ref, "name": name})
            await call(_AGENT + "start", agent)
            address = {"project_id": room.project_id, "room_id": room.room_id}
            response = await call(
                "/api/project-room/messages",
                {
                    **address,
                    "agent_id": agent["agent_id"],
                    "client_request_id": "paged",
                    "text": "续查",
                },
            )
            database = tmp_path / "core/core.sqlite3"
            turn_id = await _wait_delivery(database, response["deliveries"][0]["delivery_id"])
            if scenario == "context-full":
                await _wait_state(database, turn_id, "failed")
                with closing(sqlite3.connect(database)) as db:
                    (error,) = db.execute(
                        "SELECT error FROM deliveries JOIN turns USING(delivery_id) "
                        "WHERE turn_id = ?",
                        (turn_id,),
                    ).fetchone()
                    returned = db.execute(
                        "SELECT result FROM managed_tool_calls WHERE turn_id = ?", (turn_id,)
                    ).fetchall()
                assert len(returned) == 2 and all(
                    "next_cursor" in json.loads(v) for (v,) in returned
                )
                assert error == "MODEL_CONTEXT_BUDGET_EXCEEDED"
                assert requests == ["user"]
                return
            await _wait_state(database, turn_id, "completed")
            transcript = await call("/api/project-room/transcript", address)
            turn = next(item for item in transcript["turns"] if item["turn_id"] == turn_id)
            assert turn["reply"]["text"] == "工具调用已结算"
            assert len(turn["tool_calls"]) == 4
            if scenario == "changed-file":
                assert [pages[1][name] for name in queries] == [
                    {"error": "WORKSPACE_CURSOR_STALE"},
                    {"error": "WORKSPACE_CURSOR_STALE"},
                ]
                return
            assert [page["read_file"]["content"] for page in pages] == ["1: HIT one", "2: HIT two"]
            assert [page["search_files"]["matches"][0]["line"] for page in pages] == [1, 2]
    finally:
        await server.cleanup()
