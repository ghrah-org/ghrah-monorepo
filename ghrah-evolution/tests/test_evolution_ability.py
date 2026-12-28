# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""按请求携带的 ability 描述核验包内容并创建任务的契约测试。"""

from __future__ import annotations

import dataclasses
import sqlite3
from pathlib import Path

import pytest
from ghrah_evolution.bootstrap import build_runtime
from ghrah_evolution.core import TaskStore
from ghrah_evolution.entity.inputs import (
    AbilitySelection,
    TasksCreateInput,
    TrajectorySelection,
)
from ghrah_evolution.ports.trajectory_source import ResolvedTrajectory
from ghrah_evolution.service.ability import (
    _file_digest,
    _files_digest,
    load_selected_ability,
)
from ghrah_evolution.service.config import EvolutionConfig


def _write_package(
    root: Path,
    *,
    namespace: str = "demo",
    name: str = "cutter",
    version: str = "0.2.0",
) -> Path:
    package = root / namespace / name / version
    (package / "skills" / "design").mkdir(parents=True)
    (package / "skills" / "design" / "SKILL.md").write_text("# 设计\n", encoding="utf-8")
    (package / "ability.yaml").write_text(
        f"""format: ghrah.ability-definition
schema_version: '2'
identity:
  namespace: {namespace}
  name: {name}
  version: {version}
title: Cutter
members:
- namespace: {namespace}
  name: {name}
  member: {namespace}.{name}.design
  type: skill
  data:
    path: skills/design/SKILL.md
""",
        encoding="utf-8",
    )
    return package


def _selection(
    package: Path,
    *,
    full_name: str = "demo.cutter",
    version: str = "0.2.0",
) -> AbilitySelection:
    files = {
        path.relative_to(package).as_posix(): _file_digest(path)
        for path in sorted(package.rglob("*"))
        if path.is_file()
    }
    return AbilitySelection(
        full_name=full_name,
        version=version,
        package_root=str(package.resolve()),
        package_digest=_files_digest(files),
        files=files,
    )


def test_load_selected_ability_verifies_declared_package(tmp_path: Path) -> None:
    package = _write_package(tmp_path / "packages")
    selection = _selection(package)
    ability, report = load_selected_ability(selection)
    assert ability.full_name == "demo.cutter"
    assert ability.version == "0.2.0"
    assert ability.digest == selection.package_digest
    assert ability.package_root == package.resolve()
    assert [member.key for member in ability.members] == ["design"]
    assert report["verdict"] == "admit"
    assert report["sha256"] == selection.package_digest
    assert report["checked_members"] == 1


def test_load_selected_ability_rejects_tampered_file(tmp_path: Path) -> None:
    package = _write_package(tmp_path / "packages")
    selection = _selection(package)
    (package / "skills" / "design" / "SKILL.md").write_text("# 被改动\n", encoding="utf-8")
    with pytest.raises(ValueError, match="ability 文件摘要不一致: skills/design/SKILL.md"):
        load_selected_ability(selection)


def test_load_selected_ability_rejects_missing_file(tmp_path: Path) -> None:
    package = _write_package(tmp_path / "packages")
    selection = _selection(package)
    (package / "skills" / "design" / "SKILL.md").unlink()
    with pytest.raises(ValueError, match="ability 包成员文件缺失: skills/design/SKILL.md"):
        load_selected_ability(selection)


def test_load_selected_ability_rejects_inconsistent_package_digest(tmp_path: Path) -> None:
    package = _write_package(tmp_path / "packages")
    selection = _selection(package)
    forged = dataclasses.replace(selection, package_digest="sha256:" + "f" * 64)
    with pytest.raises(ValueError, match="ability package_digest 与文件清单不一致"):
        load_selected_ability(forged)


def test_load_selected_ability_rejects_manifest_identity_mismatch(tmp_path: Path) -> None:
    package = _write_package(tmp_path / "packages")
    with pytest.raises(ValueError, match="ability 解析不一致"):
        load_selected_ability(_selection(package, full_name="other.cutter"))
    with pytest.raises(ValueError, match="ability 版本不一致"):
        load_selected_ability(_selection(package, version="0.3.0"))


def test_load_selected_ability_rejects_non_absolute_root_and_traversal(tmp_path: Path) -> None:
    package = _write_package(tmp_path / "packages")
    selection = _selection(package)
    relative = dataclasses.replace(selection, package_root="packages/demo/cutter/0.2.0")
    with pytest.raises(ValueError, match="ability package_root 必须是绝对路径"):
        load_selected_ability(relative)

    files = dict(selection.files)
    files["../escape.txt"] = "sha256:" + "0" * 64
    escaped = dataclasses.replace(selection, files=files, package_digest=_files_digest(files))
    with pytest.raises(ValueError, match="ability 文件清单路径非法"):
        load_selected_ability(escaped)

    with pytest.raises(ValueError, match="ability 必须是包含完整版本信息的对象"):
        load_selected_ability({"full_name": "demo.cutter"})  # type: ignore[arg-type]


def _write_source_db(tmp_path: Path) -> Path:
    db_dir = tmp_path / "project-source"
    db_dir.mkdir(parents=True)
    source_db = db_dir / "action-chains.sqlite3"
    connection = sqlite3.connect(source_db)
    connection.executescript(
        """
        CREATE TABLE sessions (
            session_id TEXT, agent_name TEXT, name TEXT, root_node_id TEXT,
            active_branch_id TEXT, lifecycle TEXT, system_prompt TEXT,
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE branches (
            branch_id TEXT, session_id TEXT, name TEXT, created_at TEXT,
            head_node_id TEXT, lifecycle TEXT, parent_branch_id TEXT
        );
        CREATE TABLE nodes (
            id TEXT, session_id TEXT, created_on_branch_id TEXT,
            timestamp TEXT, iteration INTEGER, ability_names TEXT,
            messages_delta TEXT, messages_snapshot TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "s1",
            "ghrah.agent",
            "Session 1",
            "n1",
            "b1",
            "active",
            None,
            "2026-11-26T00:00:00Z",
            "2026-11-26T00:00:01Z",
        ),
    )
    connection.execute(
        "INSERT INTO branches VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("b1", "s1", "main", "2026-11-26", "n1", "active", None),
    )
    connection.execute(
        "INSERT INTO nodes VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "n1",
            "s1",
            "b1",
            "2026-11-26T00:00:01Z",
            1,
            "[]",
            '[{"role": "user", "content_blocks": [{"type": "text", "text": "设计刀具"}]}]',
            None,
        ),
    )
    connection.commit()
    connection.close()
    return source_db


class _Source:
    """固定返回一个本地轨迹快照来源的测试替身。"""

    def __init__(self, source_db: Path) -> None:
        self._source_db = source_db

    async def list(self) -> tuple[()]:
        return ()

    async def resolve(
        self,
        *,
        selections: tuple[TrajectorySelection, ...],
        session_ids: tuple[str, ...],
    ) -> tuple[ResolvedTrajectory, ...]:
        del session_ids
        return tuple(
            ResolvedTrajectory(
                project_id=selection.project_id,
                session_id=selection.session_id,
                source_db=self._source_db,
            )
            for selection in selections
        )


async def test_create_from_catalog_uses_request_ability_without_scanning_roots(
    tmp_path: Path,
) -> None:
    package = _write_package(tmp_path / "requested-packages")
    selection = _selection(package)
    source_db = _write_source_db(tmp_path)
    runtime = build_runtime(
        EvolutionConfig(
            root=tmp_path / "evolution",
            install_root=tmp_path / "empty-install-root",
        ),
        trajectory_source=_Source(source_db),
    )
    created = await runtime.lifecycle.create(
        TasksCreateInput(
            selections=(TrajectorySelection(project_id="p1", session_id="s1"),),
            ability=selection,
            task_id="evo-ability-1",
            mode="full",
        )
    )
    assert created.task_id == "evo-ability-1"

    with TaskStore(tmp_path / "evolution" / "evolution.db") as task_store:
        context = task_store.get_context("evo-ability-1").context
    ability = context["ability"]
    assert ability["full_name"] == "demo.cutter"
    assert ability["version"] == "0.2.0"
    assert ability["digest"] == selection.package_digest
    assert ability["package_root"] == str(package.resolve())
    assert context["request"]["ability_root"] == str(package.resolve())
    expected_source = str(source_db.resolve())
    assert context["request"]["selections"] == [
        {"project_id": "p1", "session_id": "s1", "source_db": expected_source}
    ]
