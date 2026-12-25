# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Observer 轨迹接口到自进化快照的端到端测试（不联网）。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from ghrah_evolution.catalog import EvolutionCatalog
from ghrah_evolution.core import normalize_session
from ghrah_evolution.interface import InterfaceError, TrajectoryInterface

PROJECT_ID = "p1"
AGENT_ID = "a1"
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


def _handler(request: httpx.Request) -> httpx.Response:
    action = request.url.path.rsplit("/", 1)[-1]
    body = json.loads(request.content or b"{}")
    if action == "project-list":
        return httpx.Response(200, json={"items": [{"project_id": PROJECT_ID, "name": "项目一"}]})
    if action == "project-agent-list":
        return httpx.Response(200, json={"items": [{"agent_id": AGENT_ID, "name": "助手"}]})
    if action == "project-agent-chain-branches":
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "branch_id": BRANCH_ID,
                        "name": "main",
                        "head_node_id": "n4",
                        "received_at": "2026-01-01T00:00:00Z",
                        "activity_at": "2026-01-01T00:00:04Z",
                    }
                ]
            },
        )
    if action == "project-agent-chain-history":
        page = _EVENTS[2:] if body.get("before") is None else _EVENTS[:2]
        cursor = None if body.get("before") is not None else str(page[-1]["sequence"])
        return httpx.Response(200, json={"items": list(reversed(page)), "next_cursor": cursor})
    if action == "project-agent-chain-turn":
        return httpx.Response(200, json=_TURN)
    return httpx.Response(404, json={"error": "NOT_FOUND"})


def _interface() -> TrajectoryInterface:
    return TrajectoryInterface("http://observer.test", transport=httpx.MockTransport(_handler))


def test_list_branches_reads_projects_agents_and_branch_counts() -> None:
    import asyncio

    records = asyncio.run(_interface().list_branches())
    assert [record["project_name"] for record in records] == ["项目一"]
    assert records[0]["agent_name"] == "助手"
    assert records[0]["branch"]["branch_id"] == BRANCH_ID


def test_catalog_lists_trajectories_from_interface() -> None:
    import asyncio

    items = asyncio.run(EvolutionCatalog().list_trajectories(interface=_interface()))
    assert len(items) == 1
    item = items[0]
    assert item.session_id == SESSION_ID
    assert item.node_count == 4
    assert item.title == "请总结技能包结构"
    assert item.started_at == "2026-01-01T00:00:00Z"


def test_resolve_pages_history_and_writes_readable_snapshot(tmp_path: Path) -> None:
    import asyncio

    catalog = EvolutionCatalog()
    items = asyncio.run(
        catalog.resolve_trajectories(
            selections=((PROJECT_ID, SESSION_ID),),
            interface=_interface(),
            snapshot_root=tmp_path,
        )
    )
    assert len(items) == 1
    snapshot = items[0]
    assert snapshot.node_count == 4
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


def test_interface_reports_unreachable_or_rejected_calls() -> None:
    import asyncio

    def reject(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "INVALID_ARGUMENT"})

    interface = TrajectoryInterface("http://observer.test", transport=httpx.MockTransport(reject))
    with pytest.raises(InterfaceError):
        asyncio.run(interface.list_projects())


def test_catalog_reports_missing_selection() -> None:
    import asyncio

    with pytest.raises(Exception) as excinfo:
        asyncio.run(
            EvolutionCatalog().resolve_trajectories(
                selections=((PROJECT_ID, "p1:a1:missing"),),
                interface=_interface(),
            )
        )
    assert "轨迹不存在" in str(excinfo.value)
