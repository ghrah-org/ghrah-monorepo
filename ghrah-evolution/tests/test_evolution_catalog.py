# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 跨 project 目录的只读契约测试。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from ghrah_evolution.catalog import CatalogError, EvolutionCatalog


class _FakeProjectStore:
    def __init__(self, records: list[object]) -> None:
        self._records = records

    async def list(self, *, archived: bool = False) -> list[object]:
        return self._records


def _project_db(root: Path, session_id: str) -> None:
    db_dir = root / "db"
    db_dir.mkdir(parents=True)
    connection = sqlite3.connect(db_dir / "action-chains.sqlite3")
    connection.executescript(
        """
        CREATE TABLE sessions (
            session_id TEXT, name TEXT, active_branch_id TEXT,
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE branches (
            branch_id TEXT, session_id TEXT, created_at TEXT
        );
        CREATE TABLE nodes (
            id TEXT, session_id TEXT, created_on_branch_id TEXT,
            timestamp TEXT, ability_names TEXT, messages_delta TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
        (session_id, "Session 1", "b1", "2026-11-26T00:00:00Z", "2026-11-26T00:00:01Z"),
    )
    connection.execute("INSERT INTO branches VALUES (?, ?, ?)", ("b1", session_id, "2026-11-26"))
    connection.execute(
        "INSERT INTO nodes VALUES (?, ?, ?, ?, ?, ?)",
        (
            "n1",
            session_id,
            "b1",
            "2026-11-26T00:00:01Z",
            '["load_skill"]',
            '[{"role": "user", "content_blocks": [{"type": "text", "text": "设计刀具"}]}]',
        ),
    )
    connection.commit()
    connection.close()


def _projects(tmp_path: Path) -> _FakeProjectStore:
    records = []
    for project_id, session_id in (("p1", "s1"), ("p2", "s2")):
        root = tmp_path / "projects" / project_id
        root.mkdir(parents=True)
        _project_db(root, session_id)
        records.append(
            SimpleNamespace(
                project_id=project_id,
                name=project_id,
                project_root_locator=str(root),
            )
        )
    return _FakeProjectStore(records)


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
    catalog = EvolutionCatalog(project_store=_projects(tmp_path))
    items = await catalog.list_trajectories()
    assert {item.session_id for item in items} == {"s1", "s2"}
    assert all(item.node_count == 1 for item in items)
    assert items[0].title == "设计刀具"
    assert "load_skill" in items[0].ability_names

    selected = await catalog.resolve_trajectories(("s1", "s2"))
    assert {item.project_id for item in selected} == {"p1", "p2"}
    assert {item.source_db for item in selected} == {
        tmp_path / "projects" / "p1" / "db" / "action-chains.sqlite3",
        tmp_path / "projects" / "p2" / "db" / "action-chains.sqlite3",
    }


async def test_catalog_resolves_late_project_store_through_provider(
    tmp_path: Path,
) -> None:
    """装配时取不到 ProjectStore 时，provider 在查询时补上。"""

    store = _projects(tmp_path)
    available: dict[str, object] = {}
    catalog = EvolutionCatalog(project_store_provider=lambda: available.get("projects"))
    with pytest.raises(CatalogError):
        await catalog.list_trajectories()

    available["projects"] = store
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


def test_service_catalog_resolves_projected_install_root(tmp_path: Path) -> None:
    from ghrah_evolution.service import EvolutionService
    from ghrah_evolution.service_config import EvolutionConfig

    install_root = tmp_path / "abilities"
    _ability(install_root, "0.1.0")
    service = EvolutionService(
        EvolutionConfig(root=tmp_path / "evolution", install_root=install_root)
    )
    item = service.catalog.resolve_ability("demo.cutter")
    assert Path(item["package_root"]) == (install_root / "demo" / "cutter" / "0.1.0").resolve()
