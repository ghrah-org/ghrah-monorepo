# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查 REST 路由的契约测试。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2 as httpx
from fastapi import FastAPI

from ghrah.subject.quality.config import QualityHttpConfig
from ghrah.subject.quality.engine.fake import FakeEngine
from ghrah.subject.quality.models import ItemStatus, Severity, StaticItem
from ghrah.subject.quality.router import create_router
from ghrah.subject.quality.service import QualityCheckService

_TERMINAL = {"done", "failed", "interrupted"}
_SKILL = "demo-guide"


def _all_pass_items() -> list[StaticItem]:
    """六项全 pass 的检查项；报告 verdict 应为 ``pass``。"""

    specs = [
        ("S1", "声明与正文一致", Severity.HIGH),
        ("S2", "description 三要素", Severity.HIGH),
        ("S3", "资源引用完整（双向）", Severity.HIGH),
        ("S4", "脚本可加载", Severity.HIGH),
        ("S6", "安全", Severity.HIGH),
        ("S7", "自一致性", Severity.WARN),
    ]
    return [
        StaticItem(
            id=check_id,
            name=name,
            severity=severity,
            status=ItemStatus.PASS,
            detail="检查通过",
            location=f"skills/{_SKILL}/SKILL.md:1",
        )
        for check_id, name, severity in specs
    ]


def _make_package(root: Path, *, version: str = "0.1.0") -> Path:
    """在 ``root`` 下造一个最小可用 ability 包（单 skill 成员）。"""

    body = (
        "---\n"
        "name: demo-guide\n"
        "description: 在需要写演示说明时使用；不适用于生产部署。\n"
        "---\n"
        "\n"
        "# Demo Guide\n"
        "\n"
        "按步骤写一份演示说明。\n"
    )
    skill_dir = root / "skills" / _SKILL
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(body, encoding="utf-8", newline="\n")
    definition = {
        "format": "ghrah.ability-definition",
        "schema_version": "1",
        "identity": {"namespace": "fixtures", "name": "demo", "version": version},
        "title": "demo",
        "description": "demo 包。",
        "members": {
            "operations": {},
            "skills": {
                _SKILL: {
                    "title": _SKILL,
                    "description": "demo-guide 的用途说明。",
                    "body": {
                        "path": f"skills/{_SKILL}/SKILL.md",
                        "media_type": "text/markdown",
                    },
                    "assets": {},
                    "references": {},
                    "scripts": {},
                }
            },
        },
    }
    (root / "ability.yaml").write_text(
        json.dumps(definition, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return root


def _service() -> QualityCheckService:
    """注入确定性引擎，测试不触碰模型端点。"""

    return QualityCheckService(engine_factory=lambda task, store: FakeEngine(_all_pass_items()))


class _Projects:
    """最小 Project 存储端口：只实现路由用到的 ``get``。"""

    def __init__(self, known: set[str]) -> None:
        self.known = known

    async def get(self, project_id: str) -> dict[str, Any] | None:
        return {"project_id": project_id} if project_id in self.known else None


@asynccontextmanager
async def _client(
    tmp_path: Path,
    *,
    project_store: Any | None = None,
    ability_roots: tuple[Path, ...] = (),
) -> AsyncIterator[httpx.AsyncClient]:
    """用 ASGI transport 直接跑路由，不起 uvicorn。"""

    config = QualityHttpConfig(root=tmp_path / "checks", max_attempts=3)
    app = FastAPI()
    app.include_router(
        create_router(
            _service(),
            config=config,
            project_store=project_store,
            ability_roots=ability_roots,
        )
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def _wait_terminal(
    client: httpx.AsyncClient,
    check_id: str,
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """轮询到终态；超时直接失败，避免测试挂死。"""

    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        response = await client.get(f"/api/v1/quality/tasks/{check_id}")
        assert response.status_code == 200
        payload = response.json()
        if payload["state"] in _TERMINAL:
            return payload
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"任务未在 {timeout}s 内结束: {payload['state']}")
        await asyncio.sleep(0.01)


async def test_config_create_and_list(tmp_path: Path) -> None:
    """``/config`` 回配置；创建默认 pending；列表能看到它。"""

    package = _make_package(tmp_path / "pkg")
    async with _client(tmp_path) as client:
        config = await client.get("/api/v1/quality/config")
        assert config.status_code == 200
        assert config.json() == {"root": str(tmp_path / "checks"), "max_attempts": 3}

        created = await client.post("/api/v1/quality/tasks", json={"package": str(package)})
        assert created.status_code == 201
        handle = created.json()
        assert handle["state"] == "pending"
        assert handle["check_id"]

        status = await client.get(f"/api/v1/quality/tasks/{handle['check_id']}")
        assert status.status_code == 200
        assert status.json()["state"] == "pending"

        listed = await client.get("/api/v1/quality/tasks")
        assert listed.status_code == 200
        page = listed.json()
        assert [item["check_id"] for item in page["items"]] == [handle["check_id"]]
        assert page["has_more"] is False
        assert page["next_cursor"] is None


async def test_start_polls_to_done_and_report_passes(tmp_path: Path) -> None:
    """``/start`` 后轮询到 done；报告 verdict=pass、六项全通过。"""

    package = _make_package(tmp_path / "pkg")
    async with _client(tmp_path) as client:
        created = await client.post(
            "/api/v1/quality/tasks",
            json={"package": str(package), "auto_start": False},
        )
        assert created.status_code == 201
        check_id = created.json()["check_id"]

        started = await client.post(f"/api/v1/quality/tasks/{check_id}/start")
        assert started.status_code == 202
        assert started.json()["state"] in {"queued", "running", "done"}

        final = await _wait_terminal(client, check_id)
        assert final["state"] == "done"

        report = await client.get(f"/api/v1/quality/tasks/{check_id}/report")
        assert report.status_code == 200
        payload = report.json()
        assert payload["verdict"] == "pass"
        assert payload["admissible_for_evolution"] is True
        assert payload["target_skill"] == _SKILL
        assert payload["static"]["skill"]["counts"]["pass"] == 6


async def test_report_before_done_is_409(tmp_path: Path) -> None:
    """任务只入库未启动时读报告是 409，不是 500。"""

    package = _make_package(tmp_path / "pkg")
    async with _client(tmp_path) as client:
        created = await client.post("/api/v1/quality/tasks", json={"package": str(package)})
        check_id = created.json()["check_id"]

        report = await client.get(f"/api/v1/quality/tasks/{check_id}/report")
        assert report.status_code == 409
        assert report.json()["detail"]["code"] == "not_ready"


async def test_unknown_check_id_is_404(tmp_path: Path) -> None:
    """未知 ``check_id`` → 404，detail 保留领域错误码。"""

    async with _client(tmp_path) as client:
        response = await client.get("/api/v1/quality/tasks/does-not-exist")
        assert response.status_code == 404
        detail = response.json()["detail"]
        assert detail["code"] == "not_found"
        assert detail["detail"]


async def test_restart_done_task_is_409(tmp_path: Path) -> None:
    """已完成的任务再点启动 → 409。"""

    package = _make_package(tmp_path / "pkg")
    async with _client(tmp_path) as client:
        created = await client.post(
            "/api/v1/quality/tasks",
            json={"package": str(package), "auto_start": True},
        )
        assert created.status_code == 201
        check_id = created.json()["check_id"]
        assert (await _wait_terminal(client, check_id))["state"] == "done"

        restarted = await client.post(f"/api/v1/quality/tasks/{check_id}/start")
        assert restarted.status_code == 409
        assert restarted.json()["detail"]["code"] == "not_ready"


async def test_missing_package_is_400(tmp_path: Path) -> None:
    """包目录不存在 → 400（调用方参数问题，不产生 check_id）。"""

    async with _client(tmp_path) as client:
        response = await client.post(
            "/api/v1/quality/tasks",
            json={"package": str(tmp_path / "no-such-package")},
        )
        assert response.status_code == 400
        detail = response.json()["detail"]
        assert detail["code"] == "invalid_request"
        assert "不存在" in detail["detail"]


async def test_project_filter_scopes_list_and_validates_project(tmp_path: Path) -> None:
    """创建时带 ``project_id``：列表按 Project 过滤；未装配 Project 时放行，未知 Project 404。"""

    package = _make_package(tmp_path / "pkg")
    async with _client(tmp_path) as client:
        created = await client.post(
            "/api/v1/quality/tasks",
            json={"package": str(package), "project_id": "proj-a"},
        )
        assert created.status_code == 201
        check_id = created.json()["check_id"]

        other = await client.post(
            "/api/v1/quality/tasks",
            json={"package": str(package), "project_id": "proj-b"},
        )
        assert other.status_code == 201

        page = await client.get("/api/v1/quality/tasks", params={"project_id": "proj-a"})
        assert page.status_code == 200
        assert [item["check_id"] for item in page.json()["items"]] == [check_id]
        assert page.json()["items"][0]["project_id"] == "proj-a"

        everything = await client.get("/api/v1/quality/tasks")
        assert len(everything.json()["items"]) == 2


async def test_unknown_project_is_404_when_project_store_is_wired(tmp_path: Path) -> None:
    """装配了 Project 端口时，未知 ``project_id`` 在创建阶段就拒绝。"""

    package = _make_package(tmp_path / "pkg")
    async with _client(tmp_path, project_store=_Projects({"proj-a"})) as client:
        ok = await client.post(
            "/api/v1/quality/tasks",
            json={"package": str(package), "project_id": "proj-a"},
        )
        assert ok.status_code == 201

        rejected = await client.post(
            "/api/v1/quality/tasks",
            json={"package": str(package), "project_id": "nope"},
        )
        assert rejected.status_code == 404
        assert rejected.json()["detail"]["code"] == "not_found"


async def test_create_with_ability_identity(tmp_path: Path) -> None:
    """POST ``{ability, ability_version, skill}`` → 201，列表里能看到该任务。"""

    ability_root = tmp_path / "ability"
    _make_package(ability_root / "fixtures" / "demo" / "0.1.0")
    async with _client(tmp_path, ability_roots=(ability_root,)) as client:
        created = await client.post(
            "/api/v1/quality/tasks",
            json={"ability": "fixtures.demo", "ability_version": "0.1.0", "skill": _SKILL},
        )
        assert created.status_code == 201
        handle = created.json()
        assert handle["state"] == "pending"
        assert handle["check_id"]

        listed = await client.get("/api/v1/quality/tasks")
        assert [item["check_id"] for item in listed.json()["items"]] == [handle["check_id"]]


async def test_create_with_ability_identity_without_version(tmp_path: Path) -> None:
    """不给 ``ability_version`` 时按安装根里的最大版本目录创建。"""

    ability_root = tmp_path / "ability"
    _make_package(ability_root / "fixtures" / "demo" / "0.1.0")
    _make_package(ability_root / "fixtures" / "demo" / "0.2.0", version="0.2.0")
    async with _client(tmp_path, ability_roots=(ability_root,)) as client:
        created = await client.post(
            "/api/v1/quality/tasks",
            json={"ability": "fixtures.demo", "skill": _SKILL},
        )
        assert created.status_code == 201
        assert created.json()["state"] == "pending"


async def test_package_and_ability_together_is_400(tmp_path: Path) -> None:
    """``package`` 与 ``ability`` 同时提供 → 400。"""

    package = _make_package(tmp_path / "pkg")
    async with _client(tmp_path) as client:
        response = await client.post(
            "/api/v1/quality/tasks",
            json={"package": str(package), "ability": "fixtures.demo"},
        )
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "invalid_request"


async def test_neither_package_nor_ability_is_400(tmp_path: Path) -> None:
    """``package`` 与 ``ability`` 都不给 → 400。"""

    async with _client(tmp_path) as client:
        response = await client.post(
            "/api/v1/quality/tasks",
            json={"skill": _SKILL},
        )
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "invalid_request"


async def test_unknown_ability_is_400(tmp_path: Path) -> None:
    """未知 Ability 身份 → 400，detail 说明搜索过的根。"""

    ability_root = tmp_path / "ability"
    ability_root.mkdir()
    async with _client(tmp_path, ability_roots=(ability_root,)) as client:
        response = await client.post(
            "/api/v1/quality/tasks",
            json={"ability": "fixtures.missing", "ability_version": "0.1.0"},
        )
        assert response.status_code == 400
        detail = response.json()["detail"]
        assert detail["code"] == "invalid_request"
        assert "找不到能力包" in detail["detail"]
