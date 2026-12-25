# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution REST 路由的最小契约测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from ghrah_evolution.core import TaskNotFoundError
from ghrah_evolution.router import create_router
from ghrah_evolution.service import EvolutionConfig


class _FakeService:
    def __init__(self, root: Path) -> None:
        self.config = EvolutionConfig(root=root)
        self.created: dict[str, Any] | None = None
        self.interface_base: str | None = None

    def create(self, **kwargs: Any) -> dict[str, Any]:
        self.created = dict(kwargs)
        self.created.update(task_id="t1", status="created")
        return self.created

    def list_tasks(self) -> list[dict[str, Any]]:
        return [{"task_id": "t1", "status": "created"}]

    def get(self, task_id: str) -> dict[str, Any]:
        if task_id == "missing":
            raise TaskNotFoundError("任务不存在")
        return {"task_id": task_id, "status": "created"}

    def get_view(self, task_id: str) -> dict[str, Any]:
        if task_id == "missing":
            raise TaskNotFoundError("任务不存在")
        return {
            "schema_version": "evolution.task-view/1",
            "task": {"task_id": task_id, "status": "created"},
            "stages": {},
            "etag": '"sha256:demo"',
        }

    def list_task_summaries(
        self,
        *,
        limit: int = 50,
        cursor: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        return {
            "items": [{"task_id": "t1", "status": "created"}],
            "next_cursor": None,
        }

    async def start(self, task_id: str) -> dict[str, Any]:
        return {"task_id": task_id, "job": "started"}

    async def retry(self, task_id: str) -> dict[str, Any]:
        return {"task_id": task_id, "job": "started"}

    async def list_trajectories(self, **kwargs: Any) -> list[dict[str, Any]]:
        self.interface_base = kwargs.get("interface_url")
        return [{"session_id": "s1", "project_id": "p1", "title": "demo"}]

    async def list_abilities(self) -> list[dict[str, Any]]:
        return [{"full_name": "demo.ability", "version": "0.1.0"}]

    def list_models(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "demo-model",
                "model_name": "demo-model",
                "api_format": "openai.chat_completions",
            }
        ]

    async def adopt(self, task_id: str) -> dict[str, Any]:
        return {"task_id": task_id, "full_name": "demo.ability", "version": "0.1.1"}

    async def rollback(self, task_id: str) -> dict[str, Any]:
        return {"task_id": task_id, "version": "0.0.0", "removed": ["0.1.1"]}

    async def cancel(self, task_id: str) -> dict[str, Any]:
        return {"task_id": task_id, "cancelled": True}

    def artifact_path(self, task_id: str, relative: str) -> Path:
        path = self.config.root / task_id / "task.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8", newline="\n")
        return path

    async def create_from_catalog(self, **kwargs: Any) -> dict[str, Any]:
        self.created = dict(kwargs)
        self.created.update(task_id="t2", status="created")
        return self.created


def test_router_contract(tmp_path: Path) -> None:
    service = _FakeService(tmp_path)
    app = FastAPI()
    app.include_router(create_router(service))  # type: ignore[arg-type]
    client = TestClient(app)

    response = client.post(
        "/api/v1/evolution/tasks",
        json={"source_db": "s.sqlite3", "ability_root": "ability"},
    )
    assert response.status_code == 201
    assert response.json()["task_id"] == "t1"
    assert service.created is not None

    catalog = client.post(
        "/api/v1/evolution/tasks",
        json={"session_ids": ["s1"], "ability_full_name": "demo.ability"},
    )
    assert catalog.status_code == 201
    assert catalog.json()["task_id"] == "t2"
    assert service.created is not None
    assert service.created["session_ids"] == ["s1"]

    across = client.post(
        "/api/v1/evolution/tasks",
        json={
            "selections": [
                {"project_id": "p1", "session_id": "s1"},
                {"project_id": "p2", "session_id": "s2"},
            ],
            "ability_full_name": "demo.ability",
        },
    )
    assert across.status_code == 201
    assert service.created is not None
    assert service.created["selections"] == [
        {"project_id": "p1", "session_id": "s1"},
        {"project_id": "p2", "session_id": "s2"},
    ]

    assert client.get("/api/v1/evolution/catalog/trajectories").status_code == 200
    assert client.get("/api/v1/evolution/catalog/abilities").status_code == 200
    assert client.get("/api/v1/evolution/models").status_code == 200
    summary = client.get("/api/v1/evolution/tasks")
    assert summary.status_code == 200
    assert summary.json()["items"][0]["task_id"] == "t1"
    assert summary.json()["next_cursor"] is None
    full = client.get("/api/v1/evolution/tasks", params={"view": "full"})
    assert full.status_code == 200
    assert full.json() == [{"task_id": "t1", "status": "created"}]
    view = client.get("/api/v1/evolution/tasks/t1/view")
    assert view.status_code == 200
    assert view.headers["etag"] == '"sha256:demo"'
    cached = client.get(
        "/api/v1/evolution/tasks/t1/view",
        headers={"If-None-Match": view.headers["etag"]},
    )
    assert cached.status_code == 304
    assert cached.content == b""
    assert client.get("/api/v1/evolution/tasks/missing/view").status_code == 404
    assert client.get("/api/v1/evolution/tasks/missing").status_code == 404
    started = client.post("/api/v1/evolution/tasks/t1/start")
    assert started.status_code == 202
    assert started.json()["job"] == "started"
    retried = client.post("/api/v1/evolution/tasks/t1/retry")
    assert retried.status_code == 202
    assert retried.json()["job"] == "started"
    run = client.post("/api/v1/evolution/tasks/t1/run")
    assert run.status_code == 202
    assert run.json()["job"] == "started"
    assert client.post("/api/v1/evolution/tasks/t1/adopt").status_code == 202
    assert client.post("/api/v1/evolution/tasks/t1/rollback").status_code == 202
    assert client.post("/api/v1/evolution/tasks/t1/cancel").status_code == 202
    artifact = client.get("/api/v1/evolution/tasks/t1/artifacts/task.json")
    assert artifact.status_code == 404
    assert client.get("/api/v1/evolution/config").status_code == 200


def test_interface_origin_prefers_observer_origin(tmp_path: Path) -> None:
    service = _FakeService(tmp_path)
    app = FastAPI()
    app.state.interface_origin = "http://127.0.0.1:4112"
    app.include_router(create_router(service))  # type: ignore[arg-type]

    response = TestClient(app).get("/api/v1/evolution/catalog/trajectories")

    assert response.status_code == 200
    assert service.interface_base == "http://127.0.0.1:4112"
