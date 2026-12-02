# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Agent 管理面 REST：DELETE 的失败映射与删除回执契约。

观察端按 ``error.code`` 分支（``agent_busy`` / ``not_found`` / ``conflict``），
这里锁住 ``project_remove_agent`` 的稳定码到 HTTP 的映射。命令层行为（忙碌
守卫、Room 清理）由 ``test_project_remove_agent_offline.py`` 覆盖。
"""

from __future__ import annotations

import json
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from ghrah.protocol.errors import ApiError
from ghrah.protocol.permission_control import (
    PermissionEffect,
    PermissionExplainRequest,
    PermissionExplainView,
)
from ghrah.protocol.problem import Problem, ProblemCode
from ghrah.protocol.views.core import AgentConfigPatch, AgentConfigUpdateView, AgentConfigView

from ghrah.subject.config import SubjectConfig
from ghrah.subject.project.models import (
    AgentDeletionState,
    AgentRecord,
    ProjectRecord,
    make_project_record,
)
from ghrah.subject.units.ability_control import (
    build_ability_control_router,
    register_ability_control_error_handlers,
)
from ghrah.subject.units.agent_control import build_agent_control_router

PROJECT_ID = "project-1"
AGENT_ID = "a" * 32


class _ProjectStore:
    """最小 ProjectStore：只实现路由用到的 ``get``。"""

    def __init__(self, record: ProjectRecord) -> None:
        self.record = record

    async def get(self, project_id: str) -> ProjectRecord | None:
        return self.record if project_id == self.record.project_id else None


class _Projects:
    """最小 ProjectManager：只实现 DELETE 路由用到的 ``handle_command``。"""

    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        self.commands: list[tuple[str, dict[str, Any]]] = []

    async def handle_command(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.commands.append((command, payload))
        return self.result

    def lifecycle_lock(self, project_id: str) -> nullcontext[None]:
        return nullcontext()


def _record() -> ProjectRecord:
    agent = AgentRecord(
        name="requirement",
        agent_id=AGENT_ID,
        desired_state="running",
        runtime_status="running",
    )
    return make_project_record(
        name="demo",
        project_root_locator="file:///tmp/demo",
    ).model_copy(update={"project_id": PROJECT_ID, "agents": [agent]})


def _app(store: _ProjectStore, projects: _Projects, *, core_ports: Any = None) -> FastAPI:
    """装配只含 agent_control 路由的最小应用；回环请求免 token。"""
    config = type(
        "_Config",
        (),
        {
            "observer_http_api_enabled": True,
            "observer_http_api_token": "",
            "ability_source": "builtin",
        },
    )()
    app = FastAPI()
    app.include_router(
        build_agent_control_router(
            config=config,  # type: ignore[arg-type]
            project_store=store,
            projects=projects,
            core_ports=core_ports,
        )
    )
    register_ability_control_error_handlers(app)
    return app


async def test_config_resource_checks_project_identity_and_maps_policy_conflict() -> None:
    updates: list[AgentConfigPatch] = []

    async def config(*, agent_id: str) -> AgentConfigView:
        return AgentConfigView(agent_id=agent_id)

    async def update_config(*, agent_id: str, change: AgentConfigPatch) -> AgentConfigUpdateView:
        updates.append(change)
        if change.root.expected_revision != 2:
            raise ApiError(
                Problem.make(
                    ProblemCode.CONFLICT,
                    detail="permission_policy_conflict",
                    details={"revision": 2},
                )
            )
        return AgentConfigUpdateView(
            agent_id=agent_id, kind=change.root.kind, revision=3, effective="inactive"
        )

    agents = SimpleNamespace(config=config, update_config=update_config)
    ports = SimpleNamespace(
        remember_locator=lambda *_: None,
        for_project=lambda _: SimpleNamespace(agents=agents),
    )
    app = _app(_ProjectStore(_record()), _Projects({}), core_ports=ports)
    path = f"/api/v1/projects/{PROJECT_ID}/agents/{AGENT_ID}/config"
    status, detail = await _request(app, "GET", path)
    assert status == 200
    assert detail["specification"]["agent_id"] == AGENT_ID
    assert detail["config"]["agent_id"] == AGENT_ID
    change = {"kind": "permission.reset", "expected_revision": 2}
    status, _ = await _request(app, "PATCH", path.replace(AGENT_ID, "unknown"), body=change)
    assert status == 404
    assert not updates
    status, conflict = await _request(app, "PATCH", path, body={**change, "expected_revision": 1})
    assert status == 409 and conflict["error"]["detail"]["revision"] == 2
    status, saved = await _request(app, "PATCH", path, body=change)
    assert status == 200 and saved["revision"] == 3


async def test_permission_explain_is_scoped_to_the_agent_path() -> None:
    calls = []

    async def explain(*, agent_id: str, request: PermissionExplainRequest) -> PermissionExplainView:
        calls.append((agent_id, request))
        return PermissionExplainView(
            decision=PermissionEffect.DENY, reason="scope", policy_revision=5
        )

    ports = SimpleNamespace(
        remember_locator=lambda *_: None,
        for_project=lambda _: SimpleNamespace(permissions=SimpleNamespace(explain=explain)),
    )
    app = _app(_ProjectStore(_record()), _Projects({}), core_ports=ports)
    path = f"/api/v1/projects/{PROJECT_ID}/agents/{AGENT_ID}/config/permission/explain"
    body = {"tool_name": "read_file", "arguments": {"file_path": "note.txt"}}
    assert (await _request(app, "POST", path.replace(AGENT_ID, "missing"), body=body))[0] == 404
    assert (await _request(app, "POST", path, body={**body, "agent_id": "spoofed"}))[0] == 400
    status, view = await _request(app, "POST", path, body=body)
    assert status == 200
    assert view["decision"] == "deny" and view["policy_revision"] == 5
    assert calls == [(AGENT_ID, PermissionExplainRequest.model_validate(body))]


async def test_project_deletion_progress_blocks_config_and_ability_writes() -> None:
    record = _record().model_copy(
        update={"deletions": [AgentDeletionState(agent_id=AGENT_ID, name="requirement")]}
    )
    store = _ProjectStore(record)
    projects = _Projects({})

    def unexpected_port(_project_id: str) -> Any:
        pytest.fail("已进入删除进度的 Agent 不应进入 Core 写侧")

    ports = SimpleNamespace(for_project=unexpected_port, remember_locator=lambda *_: None)
    app = _app(store, projects, core_ports=ports)
    app.include_router(
        build_ability_control_router(
            config=SubjectConfig(observer_http_api_enabled=True),
            project_store=store,
            core_ports=ports,
            project_lock=projects.lifecycle_lock,
        )
    )
    path = f"/api/v1/projects/{PROJECT_ID}/agents/{AGENT_ID}"
    for change in (
        {"kind": "permission.reset", "expected_revision": 0},
        {"kind": "model", "expected_revision": 0, "model": {"endpoint_name": "test"}},
    ):
        status, payload = await _request(app, "PATCH", f"{path}/config", body=change)
        assert status == 404 and payload["error"]["code"] == "not_found"
    status, payload = await _request(
        app, "DELETE", f"{path}/ability-tree/grants/files", query="expected_revision=0"
    )
    assert status == 404 and payload["error"]["code"] == "not_found"


async def test_delete_agent_reports_room_failure_as_retryable_http_error() -> None:
    projects = _Projects(
        {"success": False, "error": "agent_room_cleanup_failed", "error_detail": "Room unavailable"}
    )
    status, payload = await _delete(_app(_ProjectStore(_record()), projects))
    assert status == 503
    assert payload["error"]["code"] == "agent_room_cleanup_failed"


async def _delete(app: FastAPI, *, expected_revision: int = 1) -> tuple[int, dict[str, Any]]:
    path = f"/api/v1/projects/{PROJECT_ID}/agents/{AGENT_ID}"
    query = urlencode({"expected_revision": expected_revision})
    return await _request(app, "DELETE", path, query=query)


async def _request(
    app: FastAPI, method: str, path: str, *, query: str = "", body: dict[str, Any] | None = None
) -> tuple[int, dict[str, Any]]:
    """直接调用 ASGI 应用，避免依赖监听端口。"""
    messages: list[dict[str, Any]] = []
    encoded = b"" if body is None else json.dumps(body).encode()

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": encoded, "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "root_path": "",
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    await app(scope, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    response_body = b"".join(
        item.get("body", b"") for item in messages if item["type"] == "http.response.body"
    )
    return status, json.loads(response_body or b"{}")


async def test_delete_agent_maps_busy_command_error_to_409() -> None:
    """命令层回 ``agent_busy`` → HTTP 409，且 ``error.code`` 原样透出。"""
    record = _record()
    store = _ProjectStore(record)
    projects = _Projects(
        {
            "success": False,
            "data": None,
            "error": "agent_busy",
            "error_detail": "agent requirement is processing messages",
        }
    )

    status, payload = await _delete(_app(store, projects))

    assert status == 409, payload
    assert payload["error"]["code"] == "agent_busy"
    assert "processing messages" in payload["error"]["message"]
    assert projects.commands == [
        (
            "project_remove_agent",
            {
                "project_id": PROJECT_ID,
                "agent_id": AGENT_ID,
                "agent_name": "requirement",
                "expected_version": 1,
            },
        )
    ]


async def test_delete_agent_returns_project_version_on_success() -> None:
    """删除成功回执带项目版本，供页面下一次条件写使用。"""
    record = _record()
    store = _ProjectStore(record)
    projects = _Projects(
        {
            "success": True,
            "data": {
                "project": record.to_wire(),
                "agent_name": "requirement",
                "agent_id": AGENT_ID,
            },
            "error": None,
        }
    )

    status, payload = await _delete(_app(store, projects), expected_revision=7)

    assert status == 200, payload
    assert payload["format"] == "ghrah.agent-control.deleted.v1"
    assert payload["project_id"] == PROJECT_ID
    assert payload["agent_id"] == AGENT_ID
    assert payload["project_version"] == record.version
    assert projects.commands[0][1]["expected_version"] == 7


@pytest.mark.parametrize("missing", ["project", "agent"])
async def test_delete_agent_maps_missing_target_to_404(missing: str) -> None:
    """项目或 Agent 不存在时回 404，前端据此提示「已被删除」。"""
    record = _record()
    if missing == "project":
        store = _ProjectStore(record.model_copy(update={"project_id": "other"}))
        result: dict[str, Any] = {"success": True, "data": {}}
    else:
        store = _ProjectStore(record.model_copy(update={"agents": []}))
        result = {
            "success": False,
            "data": None,
            "error": "agent_not_found",
            "error_detail": AGENT_ID,
        }

    status, payload = await _delete(_app(store, _Projects(result)))

    assert status == 404, payload
    assert payload["error"]["code"] == "not_found"
