# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""经内核调用读取轨迹并落成自进化快照的端到端测试。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from ghrah.legacy.errors import CoreError
from ghrah_evolution.adapters.subject_trajectory import InterfaceError, TrajectoryInterface
from ghrah_evolution.bootstrap import build_runtime
from ghrah_evolution.core import normalize_session
from ghrah_evolution.entity.inputs import TrajectorySelection
from ghrah_evolution.ports.trajectory_source import CatalogError
from ghrah_evolution.routing import NO_EFFECT, Action, CallContext, encode_outcome
from ghrah_evolution.service.config import EvolutionConfig

PROJECT_ID = "0123456789abcdef0123456789abcdef"
AGENT_ID = "fedcba9876543210fedcba9876543210"
BRANCH_ID = "b1"
SESSION_ID = f"{PROJECT_ID}:{AGENT_ID}:{BRANCH_ID}"

_EVENTS = [
    {
        "sequence": "1",
        "node_id": "n1",
        "kind": "turn_started",
        "turn_id": "t1",
        "branch_id": BRANCH_ID,
        "recorded_at": "2026-01-01T00:00:01Z",
        "parent_node_id": None,
    },
    {
        "sequence": "2",
        "node_id": "n2",
        "kind": "tool_requested",
        "turn_id": "t1",
        "call_id": "c1",
        "tool_name": "load_skill",
        "branch_id": BRANCH_ID,
        "recorded_at": "2026-01-01T00:00:02Z",
        "parent_node_id": "n1",
    },
    {
        "sequence": "3",
        "node_id": "n3",
        "kind": "tool_returned",
        "turn_id": "t1",
        "call_id": "c1",
        "tool_name": "load_skill",
        "branch_id": BRANCH_ID,
        "recorded_at": "2026-01-01T00:00:03Z",
        "parent_node_id": "n2",
    },
    {
        "sequence": "4",
        "node_id": "n4",
        "kind": "turn_completed",
        "turn_id": "t1",
        "branch_id": BRANCH_ID,
        "recorded_at": "2026-01-01T00:00:04Z",
        "parent_node_id": "n3",
    },
]

_TURN = {
    "turn_id": "t1",
    "text": "请总结技能包结构",
    "reply": {"text": "结构见下"},
    "steps": [
        {
            "node_id": "n3",
            "kind": "tool_returned",
            "output": json.dumps({"alias": "ability-builder"}),
        }
    ],
}

_BRANCH = {
    "branch_id": BRANCH_ID,
    "name": "main",
    "head_node_id": "n4",
    "received_at": "2026-01-01T00:00:00Z",
    "activity_at": "2026-01-01T00:00:04Z",
}


class _Reply:
    """冒充内核回执：只暴露 ``call_provider`` 读取的字段。"""

    def __init__(self, value: dict[str, Any]) -> None:
        self.error = None
        self.delivery_status = "DELIVERED"
        self.value = value


class _FakeCaller:
    """按动作名应答的调用端点，记录每次打开与调用。"""

    def __init__(self) -> None:
        self.opened: list[tuple[str, list[str]]] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed: list[str] = []
        self.failure: CoreError | None = None
        self._paths: dict[str, str] = {}

    async def open(self, path: str, *, actions: list[str]) -> str:
        self.opened.append((path, list(actions)))
        handle = f"h-{len(self.opened)}"
        self._paths[handle] = path
        return handle

    async def invoke(
        self, handle: str, action: str, args: dict[str, Any], *, timeout_ms: int
    ) -> Any:
        self._assert_project_scope(action, args, self._paths[handle])
        self.calls.append((action, dict(args)))
        return f"i-{len(self.calls)}"

    def _assert_project_scope(self, action: str, body: dict[str, Any], path: str) -> None:
        """按 Subject project 资源规则约束动作、资源路径与请求体。"""
        root = "/scheme/project/default"
        agents = f"{root}/projects/{PROJECT_ID}/agents"
        member = f"{agents}/{AGENT_ID}"
        if action == "project_list":
            assert (path, body) == (root, {})
            return
        assert body.get("project_id") == PROJECT_ID
        if action == "project_agent_list":
            assert path == agents
            return
        assert body.get("agent_id") == AGENT_ID
        assert path == member
        assert action in {
            "project_agent_chain_branches",
            "project_agent_chain_history",
            "project_agent_chain_turn",
        }

    async def wait(self, invocation: Any, *, timeout_ms: int) -> Any:
        if self.failure is not None:
            raise self.failure
        return _Reply(self._answer(self.calls[-1][0], self.calls[-1][1]))

    async def cancel(self, invocation: Any) -> None:  # pragma: no cover - 不触发取消
        raise AssertionError("不应取消调用")

    async def close(self, handle: str) -> None:
        self.closed.append(handle)

    @staticmethod
    def _answer(action: str, body: dict[str, Any]) -> dict[str, Any]:
        if action == "project_list":
            return {"items": [{"project_id": PROJECT_ID, "name": "项目一"}]}
        if action == "project_agent_list":
            return {"items": [{"agent_id": AGENT_ID, "name": "助手"}]}
        if action == "project_agent_chain_branches":
            return {"items": [_BRANCH]}
        if action == "project_agent_chain_history":
            page = _EVENTS[2:] if body.get("before") is None else _EVENTS[:2]
            cursor = None if body.get("before") is not None else str(page[-1]["sequence"])
            return {"items": list(reversed(page)), "next_cursor": cursor}
        if action == "project_agent_chain_turn":
            return dict(_TURN)
        raise CoreError("NOT_FOUND", action)


def _interface(caller: _FakeCaller | None = None) -> TrajectoryInterface:
    return TrajectoryInterface(caller or _FakeCaller())


def test_list_branches_reads_projects_agents_and_branch_counts() -> None:
    caller = _FakeCaller()
    records = asyncio.run(_interface(caller).list_branches())
    assert [record["project_name"] for record in records] == ["项目一"]
    assert records[0]["agent_name"] == "助手"
    assert records[0]["branch"]["branch_id"] == BRANCH_ID
    root = "/scheme/project/default"
    agents = f"{root}/projects/{PROJECT_ID}/agents"
    member = f"{agents}/{AGENT_ID}"
    assert {path for path, _ in caller.opened} == {root, agents, member}
    assert caller.calls == [
        ("project_list", {}),
        ("project_agent_list", {"project_id": PROJECT_ID}),
        (
            "project_agent_chain_branches",
            {"project_id": PROJECT_ID, "agent_id": AGENT_ID},
        ),
    ]
    assert caller.closed  # 每次打开都在结束时关闭


def test_catalog_lists_trajectories_from_interface(tmp_path: Path) -> None:
    runtime = build_runtime(EvolutionConfig(root=tmp_path / "evolution"), caller=_FakeCaller())
    outcome = asyncio.run(
        runtime.dispatcher.dispatch(Action.CATALOG_TRAJECTORIES, CallContext(channel="test"), {})
    )
    assert outcome.effect == NO_EFFECT
    wire, effect = encode_outcome(Action.CATALOG_TRAJECTORIES, outcome)
    assert effect == "NO_EFFECT"
    assert len(wire) == 1
    item = wire[0]
    assert item["session_id"] == SESSION_ID
    assert item["node_count"] == 4
    assert item["title"] == "请总结技能包结构"
    assert item["started_at"] == "2026-01-01T00:00:00Z"
    assert item["source_db"] == "<observer>"
    assert item["ability_names"] == []


def test_resolve_pages_history_and_writes_readable_snapshot(tmp_path: Path) -> None:
    caller = _FakeCaller()
    runtime = build_runtime(EvolutionConfig(root=tmp_path), caller=caller)
    items = asyncio.run(
        runtime.trajectories.resolve(
            selections=(TrajectorySelection(project_id=PROJECT_ID, session_id=SESSION_ID),),
            session_ids=(),
        )
    )
    chain_calls = [
        (action, body) for action, body in caller.calls if action.startswith("project_agent_chain_")
    ]
    assert {action for action, _ in chain_calls} == {
        "project_agent_chain_branches",
        "project_agent_chain_history",
        "project_agent_chain_turn",
    }
    assert all(body["project_id"] == PROJECT_ID for _, body in chain_calls)
    assert any(body.get("before") for action, body in chain_calls if action.endswith("history"))
    assert len(items) == 1
    snapshot = items[0]
    assert snapshot.session_id == SESSION_ID
    assert snapshot.source_db.is_file()
    assert snapshot.source_db.parent == tmp_path / "trajectories"

    trajectory = normalize_session(snapshot.source_db, snapshot.session_id)
    assert trajectory.turn_count == 1
    user = next(line for line in trajectory.transcript if line.role == "user")
    assert user.content == "请总结技能包结构"
    assistant = next(line for line in trajectory.transcript if line.tool_calls)
    assert assistant.tool_calls[0].name == "load_skill"
    tool = next(line for line in trajectory.transcript if line.tool_call_id == "c1")
    assert tool.success is True
    assert tool.data == {"alias": "ability-builder"}
    assert any(line.content == "结构见下" for line in trajectory.transcript)


def test_interface_reports_rejected_calls() -> None:
    caller = _FakeCaller()
    caller.failure = CoreError("ACCESS_DENIED", "缺少许可")
    with pytest.raises(InterfaceError) as excinfo:
        asyncio.run(_interface(caller).list_projects())
    assert "ACCESS_DENIED" in str(excinfo.value)
    assert caller.closed


def test_catalog_reports_missing_selection(tmp_path: Path) -> None:
    runtime = build_runtime(EvolutionConfig(root=tmp_path), caller=_FakeCaller())
    with pytest.raises(CatalogError) as excinfo:
        asyncio.run(
            runtime.trajectories.resolve(
                selections=(
                    TrajectorySelection(project_id=PROJECT_ID, session_id="p1:a1:missing"),
                ),
                session_ids=(),
            )
        )
    assert "轨迹不存在" in str(excinfo.value)
