# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution HTTP 传输适配器契约：Pydantic 形状 → Dispatcher → wire 响应。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from ghrah_evolution.bootstrap import build_runtime
from ghrah_evolution.core import TaskStore
from ghrah_evolution.entity.inputs import TrajectorySelection
from ghrah_evolution.ports.executor import PipelineOutcome
from ghrah_evolution.ports.model_endpoints import ModelEndpointInfo, ResolvedModelEndpoint
from ghrah_evolution.ports.trajectory_source import ResolvedTrajectory, TrajectoryListing
from ghrah_evolution.service.ability import _file_digest, _files_digest
from ghrah_evolution.service.config import EvolutionConfig
from ghrah_evolution.transport.http.router import create_router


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


def _write_session_db(path: Path, session_id: str, message: str) -> Path:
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
            f'[{{"role": "user", "content_blocks": [{{"type": "text", "text": "{message}"}}]}}]',
            None,
        ),
    )
    connection.commit()
    connection.close()
    return path.resolve()


class _StrictSource:
    """按端口协议实现的轨迹来源；提供 project 列表与选择解析。"""

    def __init__(self, sources: dict[str, tuple[str, Path]]) -> None:
        self._sources = sources
        self.list_calls = 0

    async def list(self) -> tuple[TrajectoryListing, ...]:
        self.list_calls += 1
        return tuple(
            TrajectoryListing(
                session_id=session_id,
                project_id=project_id,
                project_name=f"项目{project_id}",
                branch_id="b1",
                title=f"会话{session_id}",
                node_count=1,
                started_at="2026-11-26T00:00:00Z",
                updated_at="2026-11-26T00:00:01Z",
                ability_names=(),
                source_db="<observer>",
            )
            for session_id, (project_id, _path) in self._sources.items()
        )

    async def resolve(
        self,
        *,
        selections: tuple[TrajectorySelection, ...],
        session_ids: tuple[str, ...],
    ) -> tuple[ResolvedTrajectory, ...]:
        from ghrah_evolution.ports.trajectory_source import CatalogError

        resolved: list[ResolvedTrajectory] = []
        for session_id in session_ids:
            if session_id not in self._sources:
                raise CatalogError(f"轨迹不存在: {session_id}")
            project_id, path = self._sources[session_id]
            resolved.append(
                ResolvedTrajectory(project_id=project_id, session_id=session_id, source_db=path)
            )
        for item in selections:
            session_id = str(item.session_id)
            if session_id not in self._sources:
                raise CatalogError(f"轨迹不存在: {session_id}")
            _expected_project, path = self._sources[session_id]
            resolved.append(
                ResolvedTrajectory(
                    project_id=str(item.project_id), session_id=session_id, source_db=path
                )
            )
        return tuple(resolved)


class _RouterModels:
    """不读 Agentconf 的模型目录替身，保证 HTTP 触发执行时不触碰真实模型。"""

    def list(self) -> tuple[ModelEndpointInfo, ...]:
        return (
            ModelEndpointInfo(name="test", model_name="m", api_format="openai.chat_completions"),
        )

    def resolve(self, name: str) -> ResolvedModelEndpoint:
        return ResolvedModelEndpoint(
            name=name,
            url="http://127.0.0.1:9/v1/chat/completions",
            model="m",
            api_key=None,
            api_format="openai.chat_completions",
        )


class _FakeRunner:
    """不触碰真实模型的流水线替身。"""

    def __init__(self) -> None:
        self.ran: list[str] = []

    def run(self, task_id, *, mode, target, cancel_event) -> PipelineOutcome:
        del mode, target, cancel_event
        self.ran.append(task_id)
        return PipelineOutcome(status="done", decision=None)


def _runtime(tmp_path: Path, *, api_token: str | None = None, install_root: Path | None = None):
    db_first = _write_session_db(tmp_path / "p1.sqlite3", "s1", "设计刀具")
    db_second = _write_session_db(tmp_path / "p2.sqlite3", "s2", "设计夹具")
    source = _StrictSource({"s1": ("p1", db_first), "s2": ("p2", db_second)})
    config = EvolutionConfig(
        root=tmp_path / "evolution",
        default_model="test",
        mode="ingest",
        api_token=api_token,
        install_root=install_root,
    )
    runtime = build_runtime(
        config,
        trajectory_source=source,
        runner=_FakeRunner(),
        model_catalog=_RouterModels(),
    )
    return runtime, source, db_first, db_second


def _client(runtime) -> FastAPI:
    app = FastAPI()
    app.include_router(create_router(runtime))
    return app


def test_router_contract(tmp_path: Path) -> None:
    runtime, _source, db_first, db_second = _runtime(tmp_path, install_root=tmp_path / "ability")
    package = _write_package(tmp_path / "packages")
    ability = _ability_payload(package)
    app = _client(runtime)

    with TestClient(app) as client:
        created = client.post(
            "/api/v1/evolution/tasks",
            json={
                "source_db": str(db_first),
                "ability_root": str(package),
                "task_id": "t1",
            },
        )
        assert created.status_code == 201, created.text
        assert created.json()["task_id"] == "t1"
        assert created.json()["status"] == "created"

        catalog = client.post(
            "/api/v1/evolution/tasks",
            json={"session_ids": ["s1"], "ability": ability, "task_id": "t2"},
        )
        assert catalog.status_code == 201, catalog.text
        assert catalog.json()["task_id"] == "t2"
        with TaskStore(runtime.config.root / "evolution.db") as store:
            context = store.get_context("t2").context
        stored_ability = context["ability"]
        assert stored_ability["full_name"] == "demo.ability"
        assert stored_ability["version"] == "0.1.0"
        assert stored_ability["package_root"] == str(package.resolve())
        assert stored_ability["digest"] == ability["package_digest"]
        assert context["request"]["ability_root"] == str(package.resolve())
        assert context["request"]["model_endpoint"] == "test"
        assert context["request"]["mode"] == "ingest"

        across = client.post(
            "/api/v1/evolution/tasks",
            json={
                "selections": [
                    {"project_id": "p1", "session_id": "s1"},
                    {"project_id": "p2", "session_id": "s2"},
                ],
                "ability": ability,
                "task_id": "t3",
            },
        )
        assert across.status_code == 201, across.text
        with TaskStore(runtime.config.root / "evolution.db") as store:
            across_context = store.get_context("t3").context
        assert across_context["request"]["selections"] == [
            {"project_id": "p1", "session_id": "s1", "source_db": str(db_first)},
            {"project_id": "p2", "session_id": "s2", "source_db": str(db_second)},
        ]

        legacy_name_only = client.post(
            "/api/v1/evolution/tasks",
            json={"session_ids": ["s1"], "ability_full_name": "demo.ability"},
        )
        assert legacy_name_only.status_code == 400
        partial_ability = client.post(
            "/api/v1/evolution/tasks",
            json={
                "session_ids": ["s1"],
                "ability": {"full_name": "demo.ability", "version": "0.1.0"},
            },
        )
        assert partial_ability.status_code == 422
        unknown_field = client.post(
            "/api/v1/evolution/tasks",
            json={"session_ids": ["s1"], "ability": {**ability, "unexpected": True}},
        )
        assert unknown_field.status_code == 422

        trajectories = client.get("/api/v1/evolution/catalog/trajectories")
        assert trajectories.status_code == 200
        assert [item["session_id"] for item in trajectories.json()] == ["s1", "s2"]
        assert trajectories.json()[0]["source_db"] == "<observer>"
        assert trajectories.json()[0]["ability_names"] == []
        assert client.get("/api/v1/evolution/catalog/abilities").status_code == 404
        assert client.get("/api/v1/evolution/models").status_code == 404

        summary = client.get("/api/v1/evolution/tasks")
        assert summary.status_code == 200
        page = summary.json()
        assert {item["task_id"] for item in page["items"]} == {"t1", "t2", "t3"}
        assert page["next_cursor"] is None
        assert page["items"][0]["ability"]["full_name"] == "demo.ability"

        full = client.get("/api/v1/evolution/tasks", params={"view": "full"})
        assert full.status_code == 200
        assert {item["task_id"] for item in full.json()} == {"t1", "t2", "t3"}

        view = client.get("/api/v1/evolution/tasks/t1/view")
        assert view.status_code == 200
        assert view.headers["etag"].startswith('"sha256:')
        cached = client.get(
            "/api/v1/evolution/tasks/t1/view",
            headers={"If-None-Match": view.headers["etag"]},
        )
        assert cached.status_code == 304
        assert cached.content == b""
        assert client.get("/api/v1/evolution/tasks/missing/view").status_code == 404
        assert client.get("/api/v1/evolution/tasks/missing").status_code == 404
        assert client.post("/api/v1/evolution/tasks/missing/start").status_code == 404

        cancelled = client.post("/api/v1/evolution/tasks/t1/cancel")
        assert cancelled.status_code == 202
        assert cancelled.json() == {
            "task_id": "t1",
            "cancelled": False,
            "reason": "not_running",
        }

        started = client.post("/api/v1/evolution/tasks/t1/start")
        assert started.status_code == 202
        assert started.json()["job"] == "queued"
        retried = client.post("/api/v1/evolution/tasks/t1/retry")
        assert retried.status_code == 202
        assert retried.json()["task_id"] == "t1"
        run = client.post("/api/v1/evolution/tasks/t1/run")
        assert run.status_code == 202
        assert run.json()["task_id"] == "t1"

        with TaskStore(runtime.config.root / "evolution.db") as store:
            store.begin_stage("t2", "evaluation")
            store.record_stage(
                "t2",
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
        adopted = client.post("/api/v1/evolution/tasks/t2/adopt")
        assert adopted.status_code == 202, adopted.text
        assert adopted.json()["full_name"] == "demo.ability"
        assert adopted.json()["version"] == "0.1.1"

        rolled = client.post("/api/v1/evolution/tasks/t1/rollback")
        assert rolled.status_code == 400
        assert "任务没有已采纳版本" in rolled.json()["detail"]

        artifact = client.get("/api/v1/evolution/tasks/t1/artifacts/task.json")
        assert artifact.status_code == 404
        config = client.get("/api/v1/evolution/config")
        assert config.status_code == 200
        assert config.json() == {
            "root": str(runtime.config.root),
            "default_model": "test",
            "mode": "ingest",
        }


def test_router_token_is_enforced_when_configured(tmp_path: Path) -> None:
    runtime, _source, _db_first, _db_second = _runtime(tmp_path, api_token="secret")
    app = _client(runtime)
    with TestClient(app) as client:
        assert client.get("/api/v1/evolution/config").status_code == 401
        denied = client.get("/api/v1/evolution/config", headers={"x-evolution-token": "bad"})
        assert denied.status_code == 401
        allowed = client.get("/api/v1/evolution/config", headers={"x-evolution-token": "secret"})
        assert allowed.status_code == 200


def test_catalog_trajectories_uses_injected_source_without_request_context(tmp_path: Path) -> None:
    runtime, source, _db_first, _db_second = _runtime(tmp_path)
    with TestClient(_client(runtime)) as client:
        response = client.get("/api/v1/evolution/catalog/trajectories")
    assert response.status_code == 200
    assert response.json()[0]["session_id"] == "s1"
    assert source.list_calls == 1


def test_create_task_body_ignores_unknown_top_level_fields(tmp_path: Path) -> None:
    """顶层未知字段（例如旧 ``ability_full_name``）不会静默改变语义。"""
    runtime, _source, db_first, _db_second = _runtime(tmp_path)
    package = _write_package(tmp_path / "packages")
    with TestClient(_client(runtime)) as client:
        response = client.post(
            "/api/v1/evolution/tasks",
            json={
                "source_db": str(db_first),
                "ability_root": str(package),
                "ability_full_name": "ignored.by.compat",
                "task_id": "t-compat",
            },
        )
    assert response.status_code == 201
    with TaskStore(runtime.config.root / "evolution.db") as store:
        context = store.get_context("t-compat").context
    assert context["ability"]["full_name"] == "demo.ability"


def test_task_view_reads_stage_payloads_with_array_members(tmp_path: Path) -> None:
    """已拒绝任务（聚合 no_patch、阶段 payload 含空数组）仍能生成任务视图。"""
    runtime, _source, db_first, _db_second = _runtime(tmp_path)
    package = _write_package(tmp_path / "packages")
    with TestClient(_client(runtime)) as client:
        created = client.post(
            "/api/v1/evolution/tasks",
            json={
                "source_db": str(db_first),
                "ability_root": str(package),
                "task_id": "t-rejected",
            },
        )
        assert created.status_code == 201, created.text
        with TaskStore(runtime.config.root / "evolution.db") as store:
            store.update_task(
                "t-rejected",
                status="rejected",
                error_code="no_patch",
                finished_at="2026-11-26T00:00:08+00:00",
            )
            store.record_stage(
                "t-rejected",
                "ingest",
                {
                    "schema_version": 2,
                    "status": "running",
                    "eval_split": {"eval_ids": [], "label_basis_mix": {}},
                    "label_records": [],
                    "participation": {"members": []},
                },
            )
            store.record_stage(
                "t-rejected",
                "analysis",
                {"members": [], "schema_version": 2, "summary": {"records": 0, "rejected": 0}},
            )
            store.record_stage(
                "t-rejected",
                "synthesis",
                {"members": [], "schema_version": 2, "summary": {"members": 0, "patches": 0}},
            )
            store.record_stage(
                "t-rejected",
                "aggregate",
                {
                    "ability": {
                        "base_version": "0.1.0",
                        "full_name": "demo.ability",
                        "new_version": "0.1.0",
                        "package_digest": "sha256:" + "a" * 64,
                    },
                    "members": [],
                    "schema_version": 2,
                    "status": "no_patch",
                    "warnings": [],
                },
            )
        response = client.get("/api/v1/evolution/tasks/t-rejected/view")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["task"]["status"] == "rejected"
    assert body["task"]["error_code"] == "no_patch"
    assert body["stages"]["analysis"]["payload"]["members"] == []
    assert body["stages"]["synthesis"]["payload"]["members"] == []
    assert body["stages"]["aggregate"]["payload"]["status"] == "no_patch"
    assert "evaluation" not in body["stages"]
    assert len(body["members"]) == 1
    assert body["members"][0]["key"] == "design"
    assert body["members"][0]["analysis"] is None
    assert body["members"][0]["synthesis"] is None
