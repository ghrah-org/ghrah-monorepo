import asyncio
import json

from agentconf import AgentsConfig
from agentconf.models.capability_profile import CapabilityProfile
from aiohttp import web
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery
from test_project_managed_tools import _function, _reply

_AGENT = "project/project-agent-"
_SEND = "/api/project-room/messages"
_READ = "/api/project-room/transcript"
_WRITE = {"package": "ghrah.fs", "version": "0.1.0", "member": "write_file"}


async def test_project_admission_shares_text_and_serializes_work_before_and_after_approval(
    tmp_path,
):
    prompts = ("空工具分支", "纯文本端点", "写入文件", "审批期间的文本")
    entered = {name: asyncio.Event() for name in prompts}
    release = {name: asyncio.Event() for name in prompts}
    declared = {}
    results = []

    async def infer(request):
        body = await request.json()
        messages = body["messages"]
        if messages[-1]["role"] == "tool":
            results.append((messages[-1]["tool_call_id"], json.loads(messages[-1]["content"])))
            return _reply(text="写入已结算")
        prompt = messages[-1]["content"]
        declared[prompt] = [tool["function"]["name"] for tool in body.get("tools", [])]
        entered[prompt].set()
        await release[prompt].wait()
        if prompt == "写入文件":
            return _reply(
                calls=[
                    _function(
                        "write-1",
                        "write_file",
                        '{"file_path":"receipt.txt","content":"原批准写入"}',
                    )
                ]
            )
        return _reply(text=prompt + "已完成")

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    server = web.AppRunner(app, handler_cancellation=True)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, server.addresses[0][1])
        with AgentsConfig(tmp_path / "agentconf.db") as config:
            profile = config.catalog_create(
                CapabilityProfile(
                    model_key="local/verified-text",
                    display_name="Test text-only model",
                    supports_function_calling=False,
                )
            )
            config.create_model_endpoint(
                "test-provider",
                "verified-text",
                "text",
                "openai.chat_completions",
                capabilities_key=profile.model_key,
            )
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        database = tmp_path / "core/core.sqlite3"
        written = workspace / "receipt.txt"

        async with _edition(manifest, {}) as call:
            agent, ((first, first_session), (second, second_session)) = await _create_agent(
                call, workspace
            )
            project = {"project_id": agent["project_id"]}
            third = await call(
                "project/room-create", {**project, "request_id": "tools", "name": "工具分支"}
            )
            tool_room = third["room_id"]
            tool_branch = await call(
                _AGENT + "branch-create",
                {**agent, "name": "工具分支", "request_id": "tool-branch"},
            )
            tool_session = await call(
                "project/room-member-add",
                {
                    **agent,
                    "room_id": tool_room,
                    "branch_id": tool_branch["branch_id"],
                    "expected_revision": 0,
                },
            )
            workspace_config = await call("project/workspace-agent-get", agent)
            await call(
                "project/workspace-agent-configure",
                {
                    **agent,
                    "expected_revision": workspace_config["revision"],
                    "override": None,
                    "read_roots": [str(workspace)],
                    "write_roots": [str(workspace)],
                },
            )
            await call(_AGENT + "ability-grant", {**agent, "ref": _WRITE})

            async def configure(room_id, branch_id, endpoint, selection):
                scope = {**agent, "room_id": room_id, "branch_id": branch_id}
                before = await call(_AGENT + "branch-configuration", scope)
                await call(
                    _AGENT + "branch-configure",
                    {
                        **scope,
                        "expected_head": before["head_node_id"],
                        "request_id": f"configure-{room_id}",
                        "configuration": {**before["configuration"], "model_endpoint": endpoint},
                        "tool_selection": selection,
                    },
                )

            await configure(first.room_id, first_session.branch_id, "fixture-model", [])
            selected = [{"ref": _WRITE}]
            await configure(second.room_id, second_session.branch_id, "verified-text", selected)
            await configure(tool_room, tool_session["default_branch_id"], "fixture-model", selected)
            await call(
                _AGENT + "execution-configure",
                {**agent, "configured_slots": 2, "expected_revision": 0},
            )
            await call(_AGENT + "start", agent)

            async def send(room_id, prompt, key):
                result = await call(
                    _SEND, {**agent, "room_id": room_id, "client_request_id": key, "text": prompt}
                )
                return result["deliveries"][0]["delivery_id"]

            async def state():
                return (await call(_AGENT + "get", agent))["runtime"]

            async def model_entered(prompt):
                await asyncio.wait_for(entered[prompt].wait(), 6)

            a = await send(first.room_id, prompts[0], "plain-empty")
            await model_entered(prompts[0])
            b = await send(second.room_id, prompts[1], "plain-endpoint")
            await model_entered(prompts[1])
            assert (await state())["occupied_slots"] == 2
            assert declared == {prompts[0]: [], prompts[1]: []}

            effect = await send(tool_room, prompts[2], "write")
            release[prompts[1]].set()
            await _wait_delivery(database, b, "completed")
            assert (await state())["wait_reason"] == "exclusive_wait"
            assert not entered[prompts[2]].is_set()
            release[prompts[0]].set()
            await _wait_delivery(database, a, "completed")
            await model_entered(prompts[2])
            assert declared[prompts[2]] == ["write_file"]

            other = await send(first.room_id, prompts[3], "during-approval")
            assert (await state())["wait_reason"] == "exclusive_running"
            assert not entered[prompts[3]].is_set()
            release[prompts[2]].set()
            await _wait_delivery(database, effect, "paused")
            await model_entered(prompts[3])
            assert not written.exists() and results == []
            transcript = await call(_READ, {**project, "room_id": tool_room})
            (waiting,) = transcript["turns"]
            decision = {
                **agent,
                "room_id": tool_room,
                "request_id": waiting["human_input"]["request_id"],
                "kind": "workspace_write",
                "answers": {"approve": True},
            }
            approved = await call("/api/project-room/respond", decision)
            assert approved["status"] == "responded"
            assert (await state())["wait_reason"] == "exclusive_wait"
            assert not written.exists()
            release[prompts[3]].set()
            await _wait_delivery(database, other, "completed")
            await _wait_delivery(database, effect, "completed")
            assert await call("/api/project-room/respond", decision) == approved
            assert written.read_text(encoding="utf-8") == "原批准写入"
            assert results == [
                (
                    "write-1",
                    {"file_path": str(written), "bytes_written": len("原批准写入".encode())},
                )
            ]
            finished = (await call(_READ, {**project, "room_id": tool_room}))["turns"][0]
            assert (
                finished["turn_id"] == waiting["turn_id"]
                and finished["delivery_id"] == effect
                and finished["generation"] == waiting["generation"] + 1
            )
    finally:
        for gate in release.values():
            gate.set()
        await server.cleanup()
