# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""同一组消息通过本地管理入口，核对权限边界和业务回包。"""

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from ghrah_service_manager import agent_control, control, control_transport
from ghrah_service_manager.agent_intents import open_agent_intents
from ghrah_service_manager.manifest import Service
from ghrah_service_manager.services import ServiceManager

TOKEN = "control-test"
AGENT = {"project_id": "a" * 32, "agent_id": "b" * 32}
DYNAMIC = "project-agent:" + AGENT["agent_id"]


@pytest.fixture
def manager(tmp_path):
    client = AsyncMock()
    client.spawn.side_effect = lambda service, kind, spawn_key, **kwargs: dict(
        service_key=service, spawn_key=spawn_key, pid=1, domain_id=service, reaped=False
    )
    client.kill.side_effect = lambda domain: {
        **manager._running[domain].status,
        "reaped": True,
        "exit_code": 0,
    }
    client.register.return_value = {"scheme_handles": {"api": "handle"}}
    client.call.side_effect = lambda handle, action, args: {**args, "config_revision": 0}
    service = Service(
        SimpleNamespace(key="worker", kind="agent"),
        (),
        [{"name": "api", "contract": "ghrah.service-lifecycle/v1", "actions": ["ready"]}],
        (),
    )
    policy = Mock()
    enabled = set()
    policy.status.side_effect = lambda key: (key in enabled, "instance")

    def set_enabled(key, value):
        changed = (key in enabled) != value
        (enabled.add if value else enabled.discard)(key)
        return changed

    policy.set_enabled.side_effect = set_enabled
    with open_agent_intents(tmp_path) as intents:
        manager = ServiceManager(
            client, {"template": service, "worker": service}, "template", intents, policy=policy
        )
        yield manager


@asynccontextmanager
async def transport(path, pipe, monkeypatch, serve):
    if pipe and os.name != "nt":
        # 在非 Windows 主机截取交给命名管道的回调，不冒充原生管道测试。
        @asynccontextmanager
        async def listen(address, reply):
            nonlocal handler
            handler = reply
            yield

        handler = None
        monkeypatch.setattr(control_transport, "os", SimpleNamespace(name="nt"))
        monkeypatch.setitem(
            sys.modules, "ghrah_service_manager.windows_control", SimpleNamespace(serve_pipe=listen)
        )
        async with serve(path):
            yield handler
    elif pipe:
        from ghrah_kernel.windows_pipe import pipe_address, request_line

        address = pipe_address()
        async with serve(address):

            async def send(data):
                return await asyncio.to_thread(request_line, address, data + b"\n")

            yield send
    else:
        async with serve(path):

            async def send(data):
                reader, writer = await asyncio.open_unix_connection(path)
                try:
                    writer.write(data + b"\n")
                    await writer.drain()
                    return await reader.readline()
                finally:
                    writer.close()
                    await writer.wait_closed()

            yield send


@pytest.mark.parametrize("pipe", [True] if os.name == "nt" else [False, True])
@pytest.mark.parametrize("trusted", [False, True])
async def test_local_control_contract(manager, tmp_path, monkeypatch, pipe, trusted):
    def serve(path):
        if trusted:
            return agent_control.serve_agents(path, TOKEN, manager)
        return control.serve_control(path, manager)

    async with transport(tmp_path / "ctl", pipe, monkeypatch, serve) as send:

        async def request(action, ok=True, **fields):
            frame = {"token": TOKEN, **AGENT} if trusted else {"version": 2}
            if "agent_ids" in fields:
                del frame["agent_id"]
            raw = await send(json.dumps({**frame, "action": action, **fields}).encode())
            reply = json.loads(raw)
            assert reply["ok"] is ok, reply
            if trusted:
                assert "version" not in reply
            else:
                assert reply["version"] == 2
            return reply["result"] if ok else reply["error"]

        assert not json.loads(await send(b"{"))["ok"]
        await request("start", False, unexpected=True)
        await request("restart", False)
        if trusted:
            for token in ("wrong", "错误", 1):
                await request("start", False, token=token)
            await request("start", False, agent_id="not-an-id")
            await request("start", False, project_id="invalid")
            await request("start", False, version=2)
            await request("statuses", False, agent_ids=[])
            await request("statuses", False, agent_ids=[AGENT["agent_id"]] * 21)
            await request("statuses", False, agent_ids=[None])
            assert not manager.agent_intents.running()
            started = await request("start")
            assert started["phase"] == "ready" and started["changed"]
            assert await request("status") == await manager.project_agent("status", AGENT)
            ids = [AGENT["agent_id"], *(f"{i:032x}" for i in range(19))]
            assert await request("statuses", agent_ids=ids) == manager.project_agent_statuses(
                AGENT["project_id"], ids
            )
            for action in ("start", "stop", "status"):
                await request(action, False, project_id="c" * 32)
            await request("statuses", False, project_id="c" * 32, agent_ids=ids)
            assert manager.agent_intents.running() == [AGENT]
            assert (await request("stop"))["desired_state"] == "stopped"
        else:
            await manager.project_agent("start", AGENT)
            assert await request("status") == manager.runtime_status()
            assert set(await request("status")) == {"worker"}
            await request("status", False, version=2.0)
            await request("status", False, service="worker")
            await request("start", False, service="worker", token=TOKEN)
            for key in ("template", DYNAMIC):
                for action in ("start", "stop", "enable", "disable"):
                    await request(action, False, service=key)
            manager._policy.set_enabled.assert_not_called()
            assert (await request("enable", service="worker"))["enabled"]
            assert (await request("start", service="worker"))["phase"] == "ready"
            assert (await request("disable", service="worker"))["phase"] == "ready"
            assert (await request("stop", service="worker"))["phase"] == "stopped"
            assert (await manager.project_agent("status", AGENT))["phase"] == "ready"
            await manager.project_agent("stop", AGENT)


async def test_invalid_direct_commands_cannot_change_agent_state(manager):
    await manager.project_agent("start", AGENT)
    with pytest.raises(ValueError):
        await manager.project_agent("restart", AGENT)
    with pytest.raises(ValueError):
        await manager.project_agent("stop", {**AGENT, "unexpected": True})
    with pytest.raises(ValueError):
        await manager.disable("worker", agent=AGENT)
    with pytest.raises(ValueError):
        manager.project_agent_statuses(AGENT["project_id"], [AGENT["agent_id"]] * 21)
    assert manager.agent_intents.running() == [AGENT]
    manager.client.kill.assert_not_awaited()
    await manager.project_agent("stop", AGENT)


async def test_stopped_agents_release_services_but_keep_project_ownership(manager):
    for i in range(20):
        identity = {**AGENT, "agent_id": f"{i:032x}"}
        await manager.project_agent("start", identity)
        await manager.project_agent("stop", identity)
    assert set(manager.services) == {"template", "worker"}
    assert set((await manager.snapshot()).services) == {"worker"}
    assert not manager._graph.serial
    assert not (await manager.project_agent("stop", identity))["changed"]
    with pytest.raises(ValueError, match="其他 Project"):
        await manager.project_agent("start", {**identity, "project_id": "c" * 32})
    assert (await manager.project_agent("start", identity))["phase"] == "ready"


async def test_stop_preserves_waiting_agent_restart_and_operation_lock(manager):
    await manager.project_agent("start", AGENT)
    entered, release = asyncio.Event(), asyncio.Event()
    kill = manager.client.kill.side_effect

    async def delayed(domain):
        entered.set()
        await release.wait()
        return kill(domain)

    manager.client.kill.side_effect = delayed
    async with asyncio.timeout(3):
        stop = asyncio.create_task(manager.project_agent("stop", AGENT))
        await entered.wait()
        lock = manager._graph.operation_lock(DYNAMIC)
        restart = asyncio.create_task(manager.project_agent("start", AGENT))
        while DYNAMIC not in manager._intents:
            await asyncio.sleep(0)
        assert lock.locked() and manager._graph.operation_lock(DYNAMIC) is lock
        release.set()
        await stop
        assert (await restart)["phase"] == "ready"
        assert DYNAMIC in manager.services
        await manager.project_agent("stop", AGENT)
