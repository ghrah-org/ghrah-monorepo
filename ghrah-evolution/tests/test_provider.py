# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Kernel Provider 传输适配器契约：与 evolution.toml 声明一致并经共享分派器执行。"""

from __future__ import annotations

import asyncio
import sqlite3
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from ghrah_evolution.bootstrap import build_runtime
from ghrah_evolution.core import TaskStore
from ghrah_evolution.core.domain.errors import TaskStateError
from ghrah_evolution.ports.executor import PipelineOutcome
from ghrah_evolution.ports.model_endpoints import ModelEndpointInfo, ResolvedModelEndpoint
from ghrah_evolution.ports.trajectory_source import TrajectoryListing
from ghrah_evolution.provider import SCHEMES, invoke, open_resource
from ghrah_evolution.service.ability import _file_digest, _files_digest
from ghrah_evolution.service.config import EvolutionConfig
from ghrah_kernel.provider import ProviderFault

MANIFEST = Path(__file__).resolve().parents[1] / "evolution.toml"
PROJECT_ID = "58f3d9b7f84b4bc4a99b44495c166a2c"
CONTEXT = SimpleNamespace(principal="test-principal")


def _write_package(root: Path) -> Path:
    """写入一个可被 ``load_selected_ability`` 核验的最小 ability 包。"""
    package = root / "demo" / "ability" / "0.1.0"
    (package / "skills" / "design").mkdir(parents=True)
    (package / "skills" / "design" / "SKILL.md").write_text("# 设计\n", encoding="utf-8")
    (package / "ability.yaml").write_text(
        """format: ghrah.ability-definition
schema_version: '2'
identity:
  namespace: demo
  name: ability
  version: 0.1.0
title: Ability
members:
- namespace: demo
  name: ability
  member: demo.ability.design
  type: skill
  data:
    path: skills/design/SKILL.md
""",
        encoding="utf-8",
    )
    return package


def _ability_payload(package: Path) -> dict[str, object]:
    """按 Core 能力目录的 wire 形状描述所选版本。"""
    files = {
        path.relative_to(package).as_posix(): _file_digest(path)
        for path in sorted(package.rglob("*"))
        if path.is_file()
    }
    return {
        "full_name": "demo.ability",
        "version": "0.1.0",
        "package_root": str(package.resolve()),
        "package_digest": _files_digest(files),
        "files": files,
    }


def _write_session_db(path: Path, session_id: str) -> Path:
    """写一个最小轨迹来源库（一条 session / branch / node）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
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
            session_id,
            "ghrah.agent",
            f"Session {session_id}",
            f"n-{session_id}",
            "b1",
            "active",
            None,
            "2026-11-26T00:00:00Z",
            "2026-11-26T00:00:01Z",
        ),
    )
    connection.execute(
        "INSERT INTO branches VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("b1", session_id, "main", "2026-11-26", f"n-{session_id}", "active", None),
    )
    connection.execute(
        "INSERT INTO nodes VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            f"n-{session_id}",
            session_id,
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
    return path.resolve()


class _Source:
    """按端口协议返回固定目录与选择解析结果的替身。"""

    def __init__(self, db: Path) -> None:
        self._db = db

    async def list(self) -> tuple[TrajectoryListing, ...]:
        return (
            TrajectoryListing(
                session_id="s1",
                project_id=PROJECT_ID,
                project_name="demo",
                branch_id="main",
                title="设计刀具",
                node_count=1,
                started_at="2026-11-26T00:00:00Z",
                updated_at="2026-11-26T00:00:01Z",
                ability_names=(),
                source_db="<observer>",
            ),
        )

    async def resolve(self, *, selections, session_ids):
        from ghrah_evolution.ports.trajectory_source import ResolvedTrajectory

        if selections:
            return tuple(
                ResolvedTrajectory(item.project_id, item.session_id, self._db)
                for item in selections
            )
        return tuple(ResolvedTrajectory(PROJECT_ID, item, self._db) for item in session_ids)


class _Models:
    """不读 Agentconf 的模型目录替身。"""

    def list(self) -> tuple[ModelEndpointInfo, ...]:
        return (ModelEndpointInfo("test", "m", "openai.chat_completions"),)

    def resolve(self, name: str) -> ResolvedModelEndpoint:
        return ResolvedModelEndpoint(
            name, "http://127.0.0.1:9/v1/chat/completions", "m", None, "openai.chat_completions"
        )


class _Runner:
    """不触碰真实模型的流水线替身。"""

    def run(self, task_id, *, mode, target, cancel_event) -> PipelineOutcome:
        return PipelineOutcome(status="done", decision=None)


def _runtime(tmp_path: Path):
    package = _write_package(tmp_path / "abilities")
    db = _write_session_db(tmp_path / "project-source" / "action-chains.sqlite3", "s1")
    config = EvolutionConfig(
        root=tmp_path / "evolution",
        default_model="test",
        mode="ingest",
        install_root=tmp_path / "installed",
    )
    runtime = build_runtime(
        config,
        trajectory_source=_Source(db),
        runner=_Runner(),
        model_catalog=_Models(),
        interval=0.01,
    )
    return runtime, package, db


def test_schemes_match_manifest_order() -> None:
    manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
    expected = [
        {"name": name, "contract": spec["contract"], "actions": list(spec["actions"])}
        for name, spec in manifest["schemes"].items()
    ]
    assert [dict(item) for item in SCHEMES] == expected


def test_invoke_read_actions_return_no_effect(tmp_path: Path) -> None:
    runtime, _, _ = _runtime(tmp_path)

    async def scenario():
        config = await invoke(runtime, CONTEXT, "config_get", {})
        assert config.reported_effect == "NO_EFFECT"
        assert config.value == {
            "root": str(runtime.config.root),
            "default_model": "test",
            "mode": "ingest",
        }
        catalog = await invoke(runtime, CONTEXT, "catalog_trajectories", {})
        assert catalog.reported_effect == "NO_EFFECT"
        assert catalog.value[0]["session_id"] == "s1"
        assert catalog.value[0]["source_db"] == "<observer>"
        assert catalog.value[0]["ability_names"] == []

    asyncio.run(scenario())


def test_invoke_create_reports_occurred_effect_from_result(tmp_path: Path) -> None:
    runtime, package, db = _runtime(tmp_path)

    async def scenario():
        created = await invoke(
            runtime,
            CONTEXT,
            "tasks_create",
            {
                "selections": [{"project_id": PROJECT_ID, "session_id": "s1"}],
                "ability": _ability_payload(package),
                "task_id": "provider-task-1",
                "mode": "full",
            },
        )
        assert created.reported_effect == "EFFECT_OCCURRED"
        assert created.value["task_id"] == "provider-task-1"

        got = await invoke(runtime, CONTEXT, "task_get", {"task_id": "provider-task-1"})
        assert got.reported_effect == "NO_EFFECT"
        assert got.value["task_id"] == "provider-task-1"

        cancelled = await invoke(runtime, CONTEXT, "task_cancel", {"task_id": "provider-task-1"})
        assert cancelled.reported_effect == "EFFECT_OCCURRED"
        assert cancelled.value == {
            "task_id": "provider-task-1",
            "cancelled": False,
            "reason": "not_running",
        }
        explicit = await invoke(
            runtime,
            CONTEXT,
            "tasks_create",
            {"source_db": str(db), "ability_root": str(package), "task_id": "provider-task-2"},
        )
        assert explicit.reported_effect == "EFFECT_OCCURRED"
        assert explicit.value["task_id"] == "provider-task-2"

    asyncio.run(scenario())


def test_invoke_covers_every_manifest_action(tmp_path: Path) -> None:
    runtime, package, _db = _runtime(tmp_path)
    manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
    assert list(manifest["schemes"]["evolution"]["actions"]) == list(runtime.dispatcher.actions)

    async def scenario():
        try:
            created = await invoke(
                runtime,
                CONTEXT,
                "tasks_create",
                {
                    "selections": [{"project_id": PROJECT_ID, "session_id": "s1"}],
                    "ability": _ability_payload(package),
                    "task_id": "provider-task-3",
                },
            )
            assert created.reported_effect == "EFFECT_OCCURRED"
            listed = await invoke(runtime, CONTEXT, "tasks_list", {})
            assert listed.reported_effect == "NO_EFFECT"
            assert listed.value["items"][0]["task_id"] == "provider-task-3"
            view = await invoke(runtime, CONTEXT, "task_view_get", {"task_id": "provider-task-3"})
            assert view.reported_effect == "NO_EFFECT"
            assert view.value["task"]["task_id"] == "provider-task-3"

            with TaskStore(runtime.config.root / "evolution.db") as store:
                store.begin_stage("provider-task-3", "evaluation")
                store.record_stage(
                    "provider-task-3",
                    "evaluation",
                    {
                        "adoption": {
                            "full_name": "demo.ability",
                            "version": "0.1.1",
                            "root": "/tmp/ability/demo/ability/0.1.1",
                            "package_digest": "sha256:" + "a" * 64,
                            "already_installed": False,
                        }
                    },
                )
            adopted = await invoke(runtime, CONTEXT, "task_adopt", {"task_id": "provider-task-3"})
            assert adopted.reported_effect == "EFFECT_OCCURRED"
            assert adopted.value["version"] == "0.1.1"
            with pytest.raises(TaskStateError) as rollback:
                await invoke(runtime, CONTEXT, "task_rollback", {"task_id": "provider-task-3"})
            assert "任务没有已采纳版本" in str(rollback.value)

            second = await invoke(
                runtime,
                CONTEXT,
                "tasks_create",
                {
                    "selections": [{"project_id": PROJECT_ID, "session_id": "s1"}],
                    "ability": _ability_payload(package),
                    "task_id": "provider-task-4",
                },
            )
            assert second.reported_effect == "EFFECT_OCCURRED"
            started = await invoke(runtime, CONTEXT, "task_start", {"task_id": "provider-task-4"})
            assert started.reported_effect == "EFFECT_OCCURRED"
            assert started.value["task_id"] == "provider-task-4"
            retried = await invoke(runtime, CONTEXT, "task_retry", {"task_id": "provider-task-4"})
            assert retried.reported_effect == "EFFECT_OCCURRED"
            assert retried.value["task_id"] == "provider-task-4"
        finally:
            await runtime.aclose()

    asyncio.run(scenario())


def test_invoke_maps_argument_errors_to_provider_faults(tmp_path: Path) -> None:
    runtime, _, _ = _runtime(tmp_path)

    async def scenario():
        with pytest.raises(ProviderFault) as missing:
            await invoke(runtime, CONTEXT, "tasks_create", {})
        assert missing.value.code == "INVALID_ARGUMENT"
        assert missing.value.effect == "NO_EFFECT"
        assert "需要 session_ids + ability" in str(missing.value)

        with pytest.raises(ProviderFault) as unknown:
            await invoke(runtime, CONTEXT, "no_such_action", {})
        assert unknown.value.code == "INVALID_ARGUMENT"
        assert unknown.value.effect == "NO_EFFECT"
        assert "未登记的动作" in str(unknown.value)

    asyncio.run(scenario())


def test_open_resource_returns_only_root_resource() -> None:
    provider = SimpleNamespace(
        bound={"evolution": {"name": "evolution", "actions": ["config_get"]}}
    )
    context = SimpleNamespace(scheme_id="evolution")
    opened = open_resource(provider, context, "/")
    assert opened == {
        "result": "opened",
        "provider_object_id": "evolution",
        "actions": ["config_get"],
    }
    with pytest.raises(ProviderFault) as fault:
        open_resource(provider, context, "/other")
    assert fault.value.code == "NOT_FOUND"
    assert fault.value.effect == "NO_EFFECT"
