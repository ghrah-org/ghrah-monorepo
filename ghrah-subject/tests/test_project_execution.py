import asyncio
import json
import os
import re
import sqlite3
import sys
from contextlib import asynccontextmanager, closing
from pathlib import Path

import pytest
from aiohttp import ClientSession, web
from ghrah.legacy.communication.records import BranchTarget, DeliveryState, RoomAddress
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from project_execution_fixture import ROOT, model_edition

CONVERSATION = {
    "package": "ghrah.core",
    "version": "0.1.0",
    "member": "conversation",
    "kind": "operation",
}


@asynccontextmanager
async def _edition(
    manifest: Path,
    environment: dict[str, str],
    *,
    cwd: Path | None = None,
    runtime: dict | None = None,
):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(ROOT / "ghrah-service-manager/tests/fixture_runtime.py"),
        "--fixture",
        str(manifest),
        "--control-socket",
        str(manifest.with_name("control.sock")),
        cwd=cwd or (manifest.parent if environment else ROOT),
        env={
            **{
                key: value
                for key, value in os.environ.items()
                if not key.startswith("GHRAH_SUBJECT_")
            },
            **environment,
        },
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        line = await asyncio.wait_for(process.stdout.readline(), 10)
        ready = json.loads(line) if line else {}
        assert ready.get("event") == "ready", ready
        if runtime is not None:
            runtime.update(ready)
        base = ready["services"]["observer"]["details"]["observer_url"]
        if environment and sys.platform == "linux":
            for key in ("observer", "core-abilities", "subject"):
                pid = ready["services"][key]["pid"]
                values = (Path("/proc") / str(pid) / "environ").read_bytes().split(b"\0")
                assert any(value.startswith(b"GHRAH_SUBJECT_DB_PATH=") for value in values) == (
                    key == "subject"
                )

        async with ClientSession() as session:

            async def call(
                action: str,
                args: dict | None = None,
                *,
                expected_error: str | None = None,
                form=None,
            ):
                url = (
                    f"{base}{action}" if action.startswith("/") else f"{base}/api/subject/{action}"
                )
                if form is not None:
                    request = session.post(url, data=form)
                else:
                    request = session.get(url) if args is None else session.post(url, json=args)
                async with request as response:
                    result = await response.json()
                    if expected_error is None:
                        assert response.ok, (action, response.status, result)
                    else:
                        assert not response.ok and result.get("error") == expected_error, result
                    return result

            yield call
    finally:
        if process.returncode is None:
            process.terminate()
        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
        assert process.returncode == 0, (
            stdout.decode(errors="replace"),
            stderr.decode(errors="replace"),
        )


async def _create_agent(call, workspace: Path | None, *, prefix: str = ""):
    project = await call(
        "project/project-create", {"name": "项目", "request_id": prefix + "project"}
    )
    project_id = project["project_id"]
    if workspace is not None:
        await call(
            "project/workspace-attach",
            {
                "project_id": project_id,
                "path": str(workspace),
                "name": "工作区",
                "expected_revision": 0,
                "request_id": "workspace",
            },
        )
    template = await call(
        "agent-templates/create",
        {
            "request_id": "template",
            "config": {
                "metadata": {"namespace": "test", "name": "model"},
                "model": {"endpoint_name": "fixture-model"},
                "prompt": {"system_prompt": "采用项目模型"},
                "available_members": [
                    {
                        "namespace": "ghrah",
                        "name": "core",
                        "member": "ghrah.core.conversation",
                        "type": "operation",
                        "version": "0.1.0",
                        "ability_type": "external",
                    }
                ],
            },
        },
    )
    agent = await call(
        "project/project-agent-create",
        {
            "project_id": project_id,
            "name": "受管 Agent",
            "request_id": prefix + "agent",
            "template_id": template["template_id"],
            "template_revision": 1,
            "abilities": [CONVERSATION],
        },
    )
    scope = {"project_id": project_id, "agent_id": agent["agent_id"]}
    rooms = []
    for key, name in (("a", "甲室"), ("b", "乙室")):
        room = await call(
            "project/room-create",
            {
                "project_id": project_id,
                "name": name,
                "request_id": prefix + key,
            },
        )
        room_id = room["room_id"]
        branch = await call(
            "project/project-agent-branch-create",
            {**scope, "name": name, "request_id": f"{prefix}branch-{key}"},
        )
        member = await call(
            "project/room-member-add",
            {
                **scope,
                "room_id": room_id,
                "branch_id": branch["branch_id"],
                "expected_revision": 0,
            },
        )
        rooms.append(
            (
                RoomAddress(project_id, room_id),
                BranchTarget(agent["agent_id"], member["default_branch_id"]),
            )
        )
    return scope, rooms


async def _wait_delivery(
    database: Path, delivery_id: str, expected: str | None = None
) -> str | None:
    """按受理回执等待投递达到指定状态，未指定状态时等到首次消费。"""
    async with asyncio.timeout(6):
        with closing(sqlite3.connect(database, isolation_level=None, timeout=0.25)) as reader:
            while True:
                row = reader.execute(
                    """SELECT state, turn_id FROM deliveries
                       LEFT JOIN delivery_consumptions USING(delivery_id) WHERE delivery_id=?""",
                    (delivery_id,),
                ).fetchone()
                if row and (row[0] == expected if expected else row[1] is not None):
                    return row[1]
                await asyncio.sleep(0.025)


async def _wait_state(database: Path, turn_id: str, expected: str) -> None:
    async with asyncio.timeout(6):
        with closing(sqlite3.connect(database, isolation_level=None, timeout=0.25)) as reader:
            while True:
                row = reader.execute(
                    "SELECT state FROM deliveries JOIN turns USING(delivery_id) WHERE turn_id = ?",
                    (turn_id,),
                ).fetchone()
                if row == (expected,):
                    return
                await asyncio.sleep(0.025)


@pytest.mark.parametrize("legacy_environment", [False, True], ids=["toml", "subject-env"])
async def test_managed_project_agent_calls_http_model_and_settles_room_deliveries(
    tmp_path, legacy_environment
):
    requests: list[list[dict]] = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def infer(request):
        payload = await request.json()
        assert payload["model"] == "test-model"
        messages = payload["messages"]
        requests.append(messages)
        prompt = messages[-1]["content"]
        if prompt == "等待停止":
            started.set()
            await release.wait()
        if prompt == "失败":
            return web.json_response({}, status=429)
        usage = {
            "甲一": {
                "prompt_tokens": 30,
                "completion_tokens": 5,
                "prompt_tokens_details": {"cached_tokens": 4},
            },
            "甲二": {"prompt_tokens": 0, "completion_tokens": 0},
            "重启继续": {"prompt_tokens": 8, "completion_tokens": 3},
        }.get(prompt)
        return web.json_response(
            {
                "choices": [{"message": {"content": f"模型回复：{prompt}"}}],
                **({"usage": usage} if usage is not None else {}),
            }
        )

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(
            tmp_path, runner.addresses[0][1], mapping_grant=not legacy_environment
        )
        workspace = tmp_path / "workspace"
        environment = {}
        if legacy_environment:
            data_root = tmp_path / "legacy-layout"
            workspace = data_root / "workspace"
            environment = {
                "GHRAH_SUBJECT_DB_PATH": str(data_root / "subject.db"),
                "GHRAH_SUBJECT_PROJECT_DEFAULT_ROOT_LOCATOR_TEMPLATE": (
                    tmp_path / "projects" / "{project_id}"
                ).as_uri(),
                "GHRAH_SUBJECT_WORKSPACE_ROOT": str(workspace),
                "GHRAH_SUBJECT_ABILITY_INSTALL_ROOT": str(tmp_path / "abilities"),
                "GHRAH_SUBJECT_AGENTCONF_DB_PATH": str(tmp_path / "agentconf.db"),
                "GHRAH_SUBJECT_LOG_LEVEL": "WARNING",
            }
            source = re.sub(
                r"^(?:agentconf_db_path|ability_install_root) = .*\n",
                "",
                manifest.read_text(),
                flags=re.M,
            )
            source = source.replace(f"data_dir = {json.dumps(str(tmp_path / 'subject'))}\n", "")
            source = source.replace(
                "[project_agents]\n",
                f"[project_agents]\ndata_dir = {json.dumps(str(tmp_path / 'init'))}\n",
            )
            manifest.write_text(source)
        workspace.mkdir(parents=True)
        async with _edition(manifest, environment) as call:
            storage = await call("instance-storage")
            assert storage["manifest"] == str(manifest)
            paths = {(row["label"], row["owner"]): row for row in storage["paths"]}
            subject_db = paths["Subject 数据库", "subject"]
            assert subject_db["path"] == environment.get(
                "GHRAH_SUBJECT_DB_PATH", str(tmp_path / "subject/project.sqlite3")
            )
            assert subject_db["sources"] == [
                "环境变量 · GHRAH_SUBJECT_DB_PATH"
                if legacy_environment
                else "发行版清单 · settings.subject.data_dir"
            ]
            init_db = paths["Agent 运行意图库", "init"]
            init_dir = tmp_path / ("init" if legacy_environment else "subject")
            assert init_db["path"] == str(init_dir / "project-agent-desired.sqlite3")
            assert paths["Core 数据库", "core-abilities"]["path"] == str(
                tmp_path / "core/core.sqlite3"
            )
            if legacy_environment:
                managed = paths["托管 Workspace 根", "subject"]
                assert managed["path"] == str(workspace)
                assert managed["sources"] == ["环境变量 · GHRAH_SUBJECT_WORKSPACE_ROOT"]
                assert paths["Agentconf 数据库", "agentconf-client"]["sources"] == [
                    "环境变量 · GHRAH_SUBJECT_AGENTCONF_DB_PATH"
                ]
                assert paths["能力包安装根", "core-abilities"]["sources"] == [
                    "环境变量 · GHRAH_SUBJECT_ABILITY_INSTALL_ROOT"
                ]
            assert set(storage["workspace"]) == {"protected"}
            assert "test-provider" not in json.dumps(storage, ensure_ascii=False)
            scope, rooms = await _create_agent(call, workspace)
            if legacy_environment:
                detail = await call("project/project-agent-get", scope)
                assert detail["workspace"]["next_start"] == str(workspace)
        if legacy_environment:
            assert Path(environment["GHRAH_SUBJECT_DB_PATH"]).is_file()
            assert (tmp_path / "init/project-agent-desired.sqlite3").is_file()
            assert (
                tmp_path / "projects" / scope["project_id"] / ".ghrah-workspaces.sqlite3"
            ).is_file()
        db = tmp_path / "core/core.sqlite3"
        turns = {}
        with open_core(db) as core:
            for count, (room_index, text) in enumerate(
                (
                    (0, "甲一"),
                    (1, "乙一"),
                    (0, "甲二"),
                    (1, "失败"),
                    (0, "等待停止"),
                    (1, "重启继续"),
                )
            ):
                room, target = rooms[room_index]
                receipt = core.messages.accept_external_many(
                    "viewer",
                    (target,),
                    Submission(f"request-{count}", text),
                    room=room,
                )
                turns[text] = receipt.deliveries[0].delivery.delivery_id

        async with _edition(manifest, environment) as call:
            assert await call("instance-storage") == storage
            first = await call("project/project-agent-start", scope)
            await asyncio.wait_for(started.wait(), 10)
            assert first["phase"] == "ready"
            await call("project/project-agent-stop", scope)
            await _wait_delivery(db, turns["等待停止"], "interrupted")
            await _wait_delivery(db, turns["重启继续"], "pending")
            release.set()
            replacement = await call("project/project-agent-start", scope)
            assert replacement["instance_id"] != first["instance_id"]
            await _wait_delivery(db, turns["重启继续"], "completed")
            usage = await call("project/project-agent-usage", {**scope, "window": "all"})
            assert usage["totals"] == {
                "calls": 4,
                "measured_calls": 3,
                "input_tokens": 38,
                "output_tokens": 8,
                "cache_read_tokens": 4,
                "cache_write_tokens": None,
                "cache_read_calls": 1,
                "cache_write_calls": 0,
            }
            assert usage["models"][0]["endpoint"] == "fixture-model"
            assert usage["models"][0]["model"] == "test-model"
            assert len(usage["rooms"]) == 2
            filtered = await call(
                "project/project-agent-usage",
                {
                    **scope,
                    "window": "24h",
                    "room_id": rooms[1][0].room_id,
                },
            )
            assert filtered["totals"]["calls"] == 2
            assert filtered["totals"]["measured_calls"] == 1
            assert filtered["totals"]["input_tokens"] == 8

        assert [[message["content"] for message in step] for step in requests[:3]] == [
            ["采用项目模型", "甲一"],
            ["采用项目模型", "乙一"],
            ["采用项目模型", "甲一", "模型回复：甲一", "甲二"],
        ]
        with open_core(db) as core:
            outcomes = {
                prompt: core.messages.delivery(scope["agent_id"], delivery_id)
                for prompt, delivery_id in turns.items()
            }
            assert outcomes["甲二"].reply.text == "模型回复：甲二"
            assert outcomes["失败"].delivery.error == "MODEL_RATE_LIMITED"
            assert outcomes["等待停止"].reply is None
            assert outcomes["等待停止"].delivery.state == DeliveryState.INTERRUPTED
            assert outcomes["重启继续"].delivery.instance_id == replacement["instance_id"]
            assert outcomes["重启继续"].reply.text == "模型回复：重启继续"
            terminal_events = {}
            for _, target in rooms:
                nodes = core.action_chains.history(target.agent_id, target.branch_id)
                assert (
                    nodes[0].node_id
                    == core.action_chains.configuration(
                        target.agent_id, target.branch_id
                    ).head_node_id
                )
                assert nodes[-1].kind == "root"
                assert [node.parent_node_id for node in nodes[:-1]] == [
                    node.node_id for node in nodes[1:]
                ]
                assert any(node.call_id for node in nodes if node.kind == "model_replied")
                terminal_events.update(
                    {
                        node.turn_id: node
                        for node in core.action_chains.events.history(target.agent_id)
                        if node.kind
                        in (
                            "turn_completed",
                            "turn_failed",
                            "turn_interrupted",
                        )
                    }
                )
            for outcome in outcomes.values():
                node = terminal_events[outcome.turn_id]
                assert node.kind == f"turn_{outcome.delivery.state}"
                assert node.instance_id == outcome.delivery.instance_id
                assert node.error_code == outcome.delivery.error
    finally:
        release.set()
        await runner.cleanup()


async def test_room_branch_switch_replays_original_and_model_uses_only_fork_ancestors(tmp_path):
    requests: dict[str, list[str]] = {}
    model_parameters = {}

    async def infer(request):
        payload = await request.json()
        inputs = [row["content"] for row in payload["messages"]]
        requests[inputs[-1]] = inputs
        model_parameters[inputs[-1]] = {
            key: value for key, value in payload.items() if key != "messages"
        }
        return web.json_response(
            {
                "choices": [{"message": {"content": f"回复 {inputs[-1]}"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 3},
            }
        )

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room_a, session), (room_b, _)) = await _create_agent(call, workspace)
            session_scope = {**agent, "room_id": room_a.room_id, "branch_id": session.branch_id}
            (main,) = (await call("project/project-agent-chain-branches", session_scope))["items"]
            room = {**agent, "room_id": room_a.room_id}
            other_room = {**agent, "room_id": room_b.room_id}

            async def member(call, room_id):
                (item,) = (
                    await call(
                        "project/room-member-list",
                        {"project_id": room_a.project_id, "room_id": room_id},
                    )
                )["items"]
                return item

            assert (await member(call, room_a.room_id))["default_branch_id"] == main["branch_id"]
            directory = await call("project/project-agent-chain-branches", room)
            target = next(
                row for row in directory["items"] if row["branch_id"] == session.branch_id
            )
            assert (target["branch_id"], target["head_node_id"]) == (
                main["branch_id"],
                main["head_node_id"],
            )
            assert "room_id" not in target and "session_id" not in target
            assert directory["room_delivery"]["default_branch_id"] == main["branch_id"]
            assert (await call("project/project-agent-chain-branches", other_room))[
                "init_node_id"
            ] == directory["init_node_id"]
            chain = {**session_scope, "branch_id": main["branch_id"]}
            original_config = await call("project/project-agent-branch-configuration", chain)
            assert original_config["endpoint_profile"]["model"] == "test-model"
            first_prompt = "首轮提示\n" + "x" * 18000
            configured = await call(
                "project/project-agent-branch-configure",
                {
                    **chain,
                    "expected_head": original_config["head_node_id"],
                    "request_id": "configure-before-first-turn",
                    "configuration": {
                        **original_config["configuration"],
                        "system_prompt": first_prompt,
                        "model_options": {
                            "context_window_tokens": 64000,
                            "compaction_threshold": 90,
                            "tools": False,
                            "vision": False,
                            "reasoning": True,
                            "reasoning_effort": "low",
                            "temperature": 0.4,
                            "top_p": 0.7,
                        },
                    },
                },
            )
            reloaded = await call("project/project-agent-branch-configuration", chain)
            assert reloaded["configuration"] == configured["configuration"]
            edited = await call(
                "project/project-agent-branch-configure",
                {
                    **chain,
                    "expected_head": reloaded["head_node_id"],
                    "request_id": "edit-endpoint",
                    "configuration": {**reloaded["configuration"], "model_endpoint": "future"},
                },
            )
            assert edited["configuration"]["system_prompt"] == first_prompt
            await call("project/project-agent-start", agent)
            route = "/api/project-room/messages"

            async def send(text, scope=room, **extra):
                return await call(
                    route,
                    {**scope, "text": text, "client_request_id": text.encode().hex(), **extra},
                )

            initial = await send("共同基点")
            (original,) = initial["deliveries"]
            assert original["branch_id"] == main["branch_id"] and "session_id" not in original
            original_turn = await _wait_delivery(database, original["delivery_id"], "completed")
            assert requests["共同基点"] == [first_prompt, "共同基点"]
            assert model_parameters["共同基点"] == {
                "model": "future",
                "reasoning_effort": "low",
                "temperature": 0.4,
                "top_p": 0.7,
                "max_completion_tokens": 2048,
            }
            ancestry = await call("project/project-agent-chain-history", chain)
            assert ancestry["usage"]["input_tokens"] == 10
            base = next(
                node for node in ancestry["items"] if node.get("settlement") == "turn_completed"
            )

            (later_main,) = (await send("基点以后的主线"))["deliveries"]
            other_receipt = await send("另一个 Room", other_room)
            (other_delivery,) = other_receipt["deliveries"]
            await _wait_delivery(database, later_main["delivery_id"], "completed")
            other_turn = await _wait_delivery(database, other_delivery["delivery_id"], "completed")
            assert (await member(call, room_b.room_id))["default_branch_id"] == (
                other_delivery["branch_id"]
            )

            fork = await call(
                "project/project-agent-chain-fork",
                {**chain, "node_id": base["node_id"], "name": "试验", "request_id": "fork"},
            )
            branch_id = fork["branch_id"]
            fork_scope = {**chain, "branch_id": branch_id}
            configuration = await call("project/project-agent-branch-configuration", fork_scope)
            changed = await call(
                "project/project-agent-branch-configure",
                {
                    **fork_scope,
                    "expected_head": configuration["head_node_id"],
                    "request_id": "configure-fork",
                    "configuration": {
                        **configuration["configuration"],
                        "system_prompt": "派生提示词",
                        "model_endpoint": "future-branch-endpoint",
                        "model_options": {"context_window_tokens": 32000, "temperature": 0.8},
                    },
                },
            )
            assert changed["configuration"]["model_endpoint"] == "future-branch-endpoint"
            assert (await call("project/project-agent-branch-configuration", chain))[
                "configuration"
            ] == configuration["configuration"]
            switched = await call(
                "/api/project-room/default-branch",
                {**room, "branch_id": branch_id, "expected_revision": 1},
            )
            assert switched["default_branch_id"] == branch_id
            assert (await member(call, room_a.room_id))["default_branch_id"] == branch_id

            replay = await send("共同基点")
            assert not replay["created"] and replay["message_id"] == initial["message_id"]
            assert replay["deliveries"] == [
                {
                    **original,
                    "state": "completed",
                    "turn_id": original_turn,
                    "iteration": 0,
                    "position": 0,
                }
            ]
            for text in ("派生第一轮", "派生第二轮"):
                (delivery,) = (await send(text))["deliveries"]
                assert delivery["branch_id"] == branch_id
                await _wait_delivery(database, delivery["delivery_id"], "completed")
            assert model_parameters["派生第二轮"] == {
                "model": "future-branch-endpoint",
                "temperature": 0.8,
                "max_completion_tokens": 2048,
            }
            budget = await call("project/project-agent-branch-compaction-status", fork_scope)
            assert budget["budget"]["context_window_tokens"] == 32000
            assert budget["budget"]["estimated_input_tokens"] > 0
            fork_history = await call("project/project-agent-chain-history", fork_scope)
            assert fork_history["usage"]["input_tokens"] == 30
            turn_node = await call(
                "project/project-agent-chain-node", {**fork_scope, "node_id": base["node_id"]}
            )
            assert turn_node["turn_usage"]["input_tokens"] == 10

            (main_delivery,) = (await send("显式发送给主线", branch_id=original["branch_id"]))[
                "deliveries"
            ]
            await _wait_delivery(database, main_delivery["delivery_id"], "completed")
            assert main_delivery["branch_id"] == original["branch_id"]
            await call(
                route,
                {
                    **room,
                    "text": "共同基点",
                    "client_request_id": "共同基点".encode().hex(),
                    "branch_id": original["branch_id"],
                },
                expected_error="IDEMPOTENCY_CONFLICT",
            )
            cross_room = await call(
                route,
                {
                    **agent,
                    "room_id": room_b.room_id,
                    "text": "跨 Room",
                    "client_request_id": "other-room",
                    "branch_id": branch_id,
                },
            )
            assert cross_room["deliveries"][0]["branch_id"] == branch_id
            assert cross_room["branch_head"]["branch_id"] == branch_id
            transcript = await call(
                "/api/project-room/transcript",
                {"project_id": room_a.project_id, "room_id": room_a.room_id},
            )
            assert {row["branch_id"] for row in transcript["turns"]} == {
                original["branch_id"],
                branch_id,
            }
        async with _edition(manifest, {}) as call:
            recovered = await member(call, room_b.room_id)
            assert recovered["default_branch_id"] == other_delivery["branch_id"]
            restored = await call(
                "/api/project-room/messages",
                {
                    **other_room,
                    "text": "另一个 Room",
                    "client_request_id": "另一个 Room".encode().hex(),
                },
            )
            assert not restored["created"] and restored["message_id"] == other_receipt["message_id"]
            assert restored["deliveries"] == [
                {
                    **other_delivery,
                    "state": "completed",
                    "iteration": 0,
                    "position": 0,
                    "turn_id": other_turn,
                }
            ]
            assert (await member(call, room_b.room_id))["default_branch_id"] == (
                other_delivery["branch_id"]
            )
            repeated = await call("project/room-member-add", {**other_room, "expected_revision": 1})
            assert repeated["revision"] == 1
            assert repeated["default_branch_id"] == other_delivery["branch_id"]
            assert (await member(call, room_a.room_id))["default_branch_id"] == branch_id
            after_restart = await call(
                "/api/project-room/messages",
                {**room, "text": "共同基点", "client_request_id": "共同基点".encode().hex()},
            )
            assert {key: value for key, value in after_restart.items() if key != "branch_head"} == {
                key: value for key, value in replay.items() if key != "branch_head"
            }
            authoritative = await call(
                "project/project-agent-branch-configuration",
                {
                    **room,
                    "branch_id": original["branch_id"],
                },
            )
            assert after_restart["branch_head"] == {
                "branch_id": original["branch_id"],
                "head_node_id": authoritative["head_node_id"],
            }
            continued = await call(
                "/api/project-room/messages",
                {**room, "text": "重启后的派生分支", "client_request_id": "after-restart"},
            )
            assert continued["deliveries"][0]["branch_id"] == branch_id
        assert requests["派生第一轮"] == ["派生提示词", "共同基点", "回复 共同基点", "派生第一轮"]
        assert requests["派生第二轮"] == [
            "派生提示词",
            "共同基点",
            "回复 共同基点",
            "派生第一轮",
            "回复 派生第一轮",
            "派生第二轮",
        ]
        assert "基点以后的主线" in requests["显式发送给主线"]
        assert "派生第一轮" not in requests["显式发送给主线"]
    finally:
        await runner.cleanup()
