# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 跨 project 目录的只读契约测试。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from ghrah.subject.evolution.catalog import CatalogError, EvolutionCatalog


class _FakeSessions:
    def __init__(self, sessions: dict[str, list[object]]) -> None:
        self._sessions = sessions

    async def trajectories(self) -> object:
        trajectories = []
        for sessions in self._sessions.values():
            for session in sessions:
                trajectories.append(
                    SimpleNamespace(
                        session_id=session.session_id,
                        branch_id="b1",
                        title="设计刀具",
                        node_count=1,
                        started_at=session.created_at,
                        updated_at=session.updated_at,
                        ability_names=["load_skill"],
                    )
                )
        return SimpleNamespace(trajectories=trajectories)


class _FakePort:
    def __init__(self, sessions: dict[str, list[object]]) -> None:
        self.sessions = _FakeSessions(sessions)


class _FakePorts:
    def __init__(self, ports: dict[str, _FakePort]) -> None:
        self._ports = ports

    def for_project(self, project_id: str) -> _FakePort:
        return self._ports[project_id]


class _FakeProjectStore:
    def __init__(self, records: list[object]) -> None:
        self._records = records

    async def list(self, *, archived: bool = False) -> list[object]:
        return self._records


def _projects(tmp_path: Path) -> tuple[object, object]:
    records = []
    ports = {}
    for index, (project_id, session_id) in enumerate((("p1", "s1"), ("p2", "s2")), start=1):
        root = tmp_path / "projects" / project_id
        root.mkdir(parents=True)
        session = SimpleNamespace(
            session_id=session_id,
            active_branch_id="b1",
            name="Session 1",
            created_at="2026-11-26T00:00:00Z",
            updated_at=f"2026-11-26T00:00:0{index}Z",
        )
        records.append(
            SimpleNamespace(
                project_id=project_id,
                name=project_id,
                project_root_locator=str(root),
                agents=[SimpleNamespace(agent_id=f"a{index}")],
            )
        )
        ports[project_id] = _FakePort({f"a{index}": [session]})
    return _FakeProjectStore(records), _FakePorts(ports)


def _ability(root: Path, version: str) -> None:
    package = root / "demo" / "cutter" / version
    package.mkdir(parents=True)
    (package / "ability.yaml").write_text(
        f"""format: ghrah.ability-definition
schema_version: '2'
identity:
  namespace: demo
  name: cutter
  version: {version}
title: Cutter
members:
- namespace: demo
  name: cutter
  member: demo.cutter.design
  type: skill
  data:
    path: skills/design/SKILL.md
""",
        encoding="utf-8",
    )


async def test_catalog_lists_session_grouped_trajectories(tmp_path: Path) -> None:
    store, ports = _projects(tmp_path)
    catalog = EvolutionCatalog(project_store=store, core_ports=ports)
    items = await catalog.list_trajectories()
    assert {item.session_id for item in items} == {"s1", "s2"}
    assert all(item.node_count == 1 for item in items)
    assert items[0].title == "设计刀具"
    assert "load_skill" in items[0].ability_names

    with pytest.raises(CatalogError):
        await catalog.resolve_trajectories(("s1", "s2"))


async def test_catalog_resolves_late_dependencies_through_provider(
    tmp_path: Path,
) -> None:
    """装配时取不到 Core/Project 时，provider 在查询时补上。"""

    store, ports = _projects(tmp_path)
    available: dict[str, object] = {}
    catalog = EvolutionCatalog(
        project_store_provider=lambda: available.get("projects"),
        core_ports_provider=lambda: available.get("ports"),
    )
    with pytest.raises(CatalogError):
        await catalog.list_trajectories()

    available["projects"] = store
    available["ports"] = ports
    items = await catalog.list_trajectories()
    assert {item.session_id for item in items} == {"s1", "s2"}


def test_catalog_keeps_latest_ability_version(tmp_path: Path) -> None:
    _ability(tmp_path / "abilities", "0.1.0")
    _ability(tmp_path / "abilities", "0.2.0")
    catalog = EvolutionCatalog(ability_roots=(tmp_path / "abilities",))
    abilities = catalog.list_abilities()
    assert len(abilities) == 1
    assert abilities[0]["full_name"] == "demo.cutter"
    assert abilities[0]["version"] == "0.2.0"
    assert abilities[0]["skill_count"] == 1
