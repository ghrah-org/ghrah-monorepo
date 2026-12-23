# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
# SPDX-License-Identifier: Apache-2.0

"""按需恢复跨接口回归：真实项目库、命令路由、观察端事件和 REST。"""

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest
from ghrah.protocol.envelope import envelope_from_dict
from ghrah.protocol.views.core import AgentStartView
from ouroboros import Context

from ghrah.subject.config import SubjectConfig
from ghrah.subject.project.manager import ProjectManager
from ghrah.subject.project.models import AgentRecord, make_project_record
from ghrah.subject.project.paths import ProjectPaths
from ghrah.subject.runtime.ouroboros_bridge import bridge_command
from ghrah.subject.runtime.port_transport import PortClusterHandle
from ghrah.subject.runtime.service_keys import OBSERVER_ENDPOINT, PROJECT_STORE
from ghrah.subject.units import mount_builtin_units


async def test_focus_progress_version_and_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = SubjectConfig(
        workspace_root=str(tmp_path / "ws"),
        db_path=str(tmp_path / "subject.db"),
        manifest_root=str(tmp_path / "manifests"),
    )
    project = make_project_record(name="刀具设计", project_root_locator=str(tmp_path / "project"))
    pid = project.project_id
    ProjectPaths.from_locator(project.project_root_locator).initialize(pid)
    agent = AgentRecord(project_id=pid, name="Cutter", agent_id="a1", runtime_status="running")
    stopped = AgentRecord(
        project_id=pid,
        name="Stopped",
        agent_id="a2",
        desired_state="stopped",
        runtime_status="stopped",
    )
    project = project.model_copy(update={"agents": [agent, stopped]})
    entered = asyncio.Event()
    release = asyncio.Event()
    fail = False

    async def start(handle: PortClusterHandle, agent_id: str) -> AgentStartView:
        assert handle.project_id == pid and agent_id == agent.agent_id
        entered.set()
        await release.wait()
        if fail:
            raise RuntimeError("snapshot missing")
        return AgentStartView(agent_id=agent_id, recovery_mode="resumed" if first else "created")

    first = True
    monkeypatch.setattr(PortClusterHandle, "start_assembly", start)
    async with Context() as ctx:
        await mount_builtin_units(ctx, cfg, profile="full")
        await ctx.get(PROJECT_STORE.name).upsert(project)
        endpoint = ctx.get(OBSERVER_ENDPOINT.name)
        transport = httpx2.ASGITransport(app=endpoint.app)
        path = f"/api/v1/projects/{pid}"
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            version = (await client.get(path)).json()["version"]
            request = asyncio.create_task(client.post(f"{path}/focus"))
            try:
                async with asyncio.timeout(5):
                    await entered.wait()
                    rows = (await client.get(f"{path}/agents")).json()["agents"]
                    assert [a["runtime"]["availability"] for a in rows] == ["starting", "offline"]
                    detail = (await client.get(f"{path}/agents/a1")).json()
                    assert detail["runtime"]["availability"] == "starting"
                    listed = await bridge_command(ctx, "list_agents", {"project_id": pid})
                    assert [a["runtime_state"] for a in listed["data"]["agents"]] == [
                        "starting",
                        "stopped",
                    ]
            finally:
                release.set()
                response = await request
            assert response.json()["agents_restored"] == 1
            assert (await client.get(path)).json()["version"] == version
            change = {"description": "first save", "expected_version": version}
            assert (await client.patch(path, json=change)).status_code == 200
            assert (await client.patch(path, json=change)).status_code == 409

            # 替身未向 Core 注册实例，下一次 focus 仍能重新尝试。
            first = False
            fail = True
            failed = await client.post(f"{path}/focus")
            assert failed.status_code == 503
            error = failed.json()["error"]
            assert error["code"] == "recovery_failed"
            assert error["message"] == "Cutter: snapshot missing"
            assert error["detail"]["agent_results"][0]["agent_id"] == "a1"
            assert (await client.get(f"{path}/agents/a1")).json()["runtime"][
                "availability"
            ] == "offline"
            fail = False
            retry = await client.post(f"{path}/focus")
            assert retry.json()["agents_initialized"] == 1
            assert (await client.post("/api/v1/projects/missing/focus")).status_code == 404
            latest = (await client.get(path)).json()
            assert latest["version"] == version + 3
            assert latest["agents"][0]["last_error"] == ""
            events = endpoint.observer_event_bus.event_store.replay_since(0)
            updates = [e["payload"]["project"] for e in events if e["type"] == "project_updated"]
            assert [p["version"] for p in updates] == [version + 1, version + 2, version + 3]
            progress = [e["payload"] for e in events if e["type"] == "recovery_progress"]
            assert progress[0] == {"project_id": pid, "pending_agent_ids": ["a1"]}
            assert progress[-1] == {"project_id": pid, "pending_agent_ids": []}


async def test_websocket_retries_only_failed_agents_without_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """关闭 HTTP 管理面后，WS 仍能按项目恢复，部分失败可单独重试。"""
    cfg = SubjectConfig(
        workspace_root=str(tmp_path / "ws"),
        db_path=str(tmp_path / "subject.db"),
        manifest_root=str(tmp_path / "manifests"),
        observer_http_api_enabled=False,
    )
    project = make_project_record(name="刀具设计", project_root_locator=str(tmp_path / "project"))
    pid = project.project_id
    ProjectPaths.from_locator(project.project_root_locator).initialize(pid)
    agents = [AgentRecord(project_id=pid, name=name, agent_id=name) for name in ("A", "B")]
    calls: list[str] = []
    live: set[str] = set()

    async def listed(
        handle: PortClusterHandle, project_id: str | None = None
    ) -> list[dict[str, Any]]:
        return [{"agent_id": aid, "name": aid} for aid in live]

    async def start(handle: PortClusterHandle, agent_id: str) -> AgentStartView:
        calls.append(agent_id)
        if agent_id == "B" and calls.count("B") == 1:
            raise RuntimeError("snapshot missing")
        live.add(agent_id)
        return AgentStartView(agent_id=agent_id, recovery_mode="resumed")

    monkeypatch.setattr(PortClusterHandle, "list_agents", listed)
    monkeypatch.setattr(PortClusterHandle, "start_assembly", start)
    async with Context() as ctx:
        await mount_builtin_units(ctx, cfg, profile="full")
        await ctx.get(PROJECT_STORE.name).upsert(project.model_copy(update={"agents": agents}))
        endpoint = ctx.get(OBSERVER_ENDPOINT.name)
        message = envelope_from_dict({"type": "reconcile_project", "payload": {"project_id": pid}})
        failure = await endpoint.router.handle_command(message, "observer")
        assert failure.payload.error == "recovery_failed"
        assert failure.payload.error_detail == "B: snapshot missing"
        assert failure.payload.data["agents_restored"] == failure.payload.data["agents_failed"] == 1
        retry = await endpoint.router.handle_command(message, "observer")
        assert retry.payload.success
        assert retry.payload.data["agents_restored"] == 1
        assert calls == ["A", "B", "B"]


async def test_send_message_during_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """直发只等待目标，失败、取消和超时均不投递，也不打断其他请求。"""
    cfg = SubjectConfig(
        workspace_root=str(tmp_path / "ws"),
        db_path=str(tmp_path / "subject.db"),
        manifest_root=str(tmp_path / "manifests"),
    )
    project = make_project_record(name="刀具设计", project_root_locator=str(tmp_path / "project"))
    pid = project.project_id
    ProjectPaths.from_locator(project.project_root_locator).initialize(pid)
    agents = [AgentRecord(project_id=pid, name=name, agent_id=name) for name in ("A", "B")]
    entered = asyncio.Event()
    release_a = asyncio.Event()
    release_b = asyncio.Event()
    waiting = asyncio.Event()
    sent: list[dict[str, Any]] = []
    wait = ProjectManager.wait_for_recovery

    async def observe(manager: ProjectManager, project_id: str, agent_key: str) -> None:
        waiting.set()
        await wait(manager, project_id, agent_key)

    async def start(handle: PortClusterHandle, agent_id: str) -> AgentStartView:
        if agent_id == "A":
            entered.set()
            await release_a.wait()
            return AgentStartView(agent_id=agent_id, recovery_mode="resumed")
        await release_b.wait()
        raise RuntimeError("snapshot missing")

    async def runtime(handle: PortClusterHandle, agent_id: str) -> dict[str, str]:
        return {"availability": "online" if agent_id == "A" and release_a.is_set() else "offline"}

    async def dispatch(
        handle: PortClusterHandle, command: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        assert command == "send_message" and handle.project_id == pid
        sent.append(payload)
        return {"success": True, "data": {"content": "reply"}}

    monkeypatch.setattr(ProjectManager, "wait_for_recovery", observe)
    monkeypatch.setattr(PortClusterHandle, "start_assembly", start)
    monkeypatch.setattr(PortClusterHandle, "get_entity_runtime", runtime)
    monkeypatch.setattr(PortClusterHandle, "dispatch", dispatch)
    async with Context() as ctx, asyncio.timeout(8):
        await mount_builtin_units(ctx, cfg, profile="full")
        await ctx.get(PROJECT_STORE.name).upsert(project.model_copy(update={"agents": agents}))

        async def send(name: str, **options: Any) -> dict[str, Any]:
            payload = {"project_id": pid, "agent_id": name, "target": name, "content": "hello"}
            return await bridge_command(ctx, "send_message", {**payload, **options})

        assert (await send("A"))["error"] == "agent_offline"
        async with asyncio.TaskGroup() as group:
            focus = group.create_task(bridge_command(ctx, "reconcile_project", {"project_id": pid}))
            await entered.wait()
            assert (await send("A", target="B"))["error"] == "agent_identity_mismatch"
            assert (await send("A", timeout=0.01))["error"] == "agent_starting"
            waiting.clear()
            cancelled = group.create_task(send("A"))
            await waiting.wait()
            cancelled.cancel()
            waiting.clear()
            direct = group.create_task(send("A", timeout=5))
            await waiting.wait()
            waiting.clear()
            failed = group.create_task(send("B"))
            await waiting.wait()
            assert sent == []
            release_a.set()
            assert (await direct)["data"]["content"] == "reply"
            assert not focus.done() and not failed.done()
            release_b.set()
            failure = await failed
            assert failure["error"] == "recovery_failed"
            assert "snapshot missing" in failure["error_detail"]
        assert len(sent) == 1
        assert sent[0]["agent_id"] == "A" and sent[0]["content"] == "hello"
        assert 0 < sent[0]["timeout"] < 5
