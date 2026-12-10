import asyncio
import json
import secrets
import sqlite3
import sys
from contextlib import closing
from multiprocessing import Pipe
from pathlib import Path

import pytest
from fixture_manifest import load_manifest
from ghrah_kernel.client import RemoteError, RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.integration.assembly import host_configuration
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.wire import MessageConnection
from ghrah_service_manager.services import ServiceManager

WORKSPACE = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("service", "component", "disabled"),
    [
        ("core-abilities", "ghrah-core/core-management.toml", True),
        ("core-abilities", "ghrah-core/core-management.toml", False),
        ("core-runtime", "ghrah-core/component.toml", False),
    ],
    ids=["management-disabled", "management-default", "minimal-default"],
)
async def test_core_ability_distribution_starts_without_observer_or_subject(
    tmp_path, service, component, disabled
):
    from ghrah.agents.directory import AgentTemplate
    from ghrah.communication.submission import Submission
    from ghrah.core import open_core

    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("archive", "worker").agent_id
        (session,) = core.agents.sessions(agent)
        target = core.messages.default_target(agent, session.session_id)
        run = core.agents.attach_run(agent, "initial-run")
        core.messages.accept_external("viewer", target, Submission("archive-msg", "回读历史"))
        core.messages.complete(core.messages.claim(run), "历史回复")
        path_scope = (agent, session.session_id, target.branch_id)
        expected_ids = [node.node_id for node in core.action_chains.history(*path_scope)]
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE action_chain_nodes SET recorded_at='2023-11-14T22:13:20Z'")
    path = tmp_path / "headless-abilities.toml"
    components = [
        str(WORKSPACE / "ghrah-kernel/component.toml"),
        str(WORKSPACE / component),
    ]
    archive_config = (
        f"[settings.{service}.action_chain_archive]\nenabled = false\n" if disabled else ""
    )
    path.write_text(
        f"""
schema = 1
version = "test-headless-abilities"
services = ["names", "{service}"]
components = {json.dumps(components, ensure_ascii=False)}
[settings.{service}]
data_dir = {json.dumps(str(tmp_path), ensure_ascii=False)}
model_url = "http://127.0.0.1:1/unused"
model_name = "unused"
"""
        + archive_config,
        encoding="utf-8",
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(WORKSPACE / "ghrah-service-manager/tests/fixture_runtime.py"),
        "--fixture",
        str(path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        ready = json.loads(await asyncio.wait_for(process.stdout.readline(), 10))
        assert ready["event"] == "ready", ready
        assert set(ready["services"]) == {"names", service}
        if not disabled:
            with closing(sqlite3.connect(database)) as db:
                async with asyncio.timeout(8):
                    while not db.execute("SELECT 1 FROM action_archive_batches LIMIT 1").fetchone():
                        await asyncio.sleep(0.02)
    finally:
        if process.returncode is None:
            process.terminate()
        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
    assert process.returncode == 0, (stdout, stderr)
    assert database.is_file()
    with open_core(database) as core:
        assert [node.node_id for node in core.action_chains.history(*path_scope)] == expected_ids
        assert (core.archives.capacity().published_data_bytes == 0) is disabled


async def test_agent_runs_and_restores_via_kernel_without_room_or_observer(tmp_path):
    path = tmp_path / "headless.toml"
    components = [
        str(WORKSPACE / name)
        for name in (
            "ghrah-kernel/component.toml",
            "ghrah-subject/fixed-agent.toml",
            "ghrah-observer-backend/component.toml",
        )
    ]
    path.write_text(
        f"""
schema = 1
version = "test-headless"
services = ["names", "agent-runtime"]
components = {json.dumps(components, ensure_ascii=False)}
[settings.agent-runtime]
data_dir = {json.dumps(str(tmp_path), ensure_ascii=False)}
model_mode = "offline"
[[access]]
subject = "observer"
resource = "agent-runtime"
actions = ["status", "append", "list"]
""",
        encoding="utf-8",
    )
    distribution = load_manifest(path)
    catalog, _ = host_configuration(distribution.host)
    kernel = Kernel(launch_catalog=catalog, version=distribution.version)
    clients = []

    async def connect(name, role):
        own, peer = Pipe()
        token = secrets.token_hex(16)
        kernel.attach_caller(
            peer,
            token,
            role,
            principal=Subject("ghrah", name, "service").ref,
            resolution_scope="system",
        )
        client = KernelClient(RpcClient(AsyncEndpoint(MessageConnection(own))))
        clients.append(client)
        await client.hello(token, requires_ns_root=role != "bootstrap")
        return client

    async def turns(client, handle, count):
        async with asyncio.timeout(3):
            while True:
                items = (await client.call(handle, "list", {}))["turns"]
                if len(items) == count and all(item["state"] == "completed" for item in items):
                    return items
                await asyncio.sleep(0.02)

    try:
        admin = await connect("init", "bootstrap")
        manager = ServiceManager(admin, distribution.services)
        for key in distribution.initial:
            await manager.enable(key)
        observer = await connect("observer", "observer")
        denied = await connect("agent-runtime", "peer")
        agent = await observer.open("/scheme/agent/default")
        assert (await observer.call(agent, "status", {}))["agent_id"] == "default"
        target = "/scheme/message/default"
        with pytest.raises(RemoteError, match="没有 Agent 授权"):
            await denied.open(target)
        before = await observer.open(target)
        first = await observer.call(
            before, "append", {"text": "苹果", "client_request_id": "first"}
        )
        complete = await turns(observer, before, 1)
        assert complete[0]["reply_to"] == first["message_id"]
        await manager.disable("agent-runtime")
        with pytest.raises(RemoteError):
            await observer.call(before, "list", {})
        await manager.enable("agent-runtime")
        after = await observer.open(target)
        await observer.call(
            after, "append", {"text": "上次说了什么", "client_request_id": "second"}
        )
        assert (await turns(observer, after, 2))[-1]["reply"].endswith("苹果")
        assert await manager.shutdown() == ["agent-runtime", "names"]
        await admin.shutdown()
    finally:
        await kernel.aclose()
        await asyncio.gather(*(client.aclose() for client in clients))
    assert kernel.report()["stats"]["domains_live"] == 0
