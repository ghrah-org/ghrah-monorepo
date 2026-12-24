# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""独立 FastAPI 应用的端到端测试：lifespan、全流程 HTTP 与边界错误。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from ghrah.subject.quality.app import create_app
from ghrah.subject.quality.config import QualityHttpConfig
from ghrah.subject.quality.engine.fake import FakeEngine
from ghrah.subject.quality.service import QualityCheckService

from .domain_helpers import all_pass_items, make_package

_BASE = "/api/v1/quality"


class _TrackingService(QualityCheckService):
    """记录 lifespan 是否调用过 ``aclose`` 的真实服务。"""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.closed = False

    async def aclose(self) -> None:
        """关闭时打标并委托父类释放资源。"""

        self.closed = True
        await super().aclose()


def _wait_state(client: TestClient, check_id: str, states: set[str]) -> dict[str, Any]:
    """轮询任务直到进入期望状态；超时让断言失败而非静默返回。"""

    deadline = time.monotonic() + 5.0
    current: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"{_BASE}/tasks/{check_id}")
        assert response.status_code == 200
        current = response.json()
        if current["state"] in states:
            return current
        time.sleep(0.01)
    raise AssertionError(f"任务未进入 {states}: {current}")


def test_lifespan_serves_config_and_closes_service(tmp_path: Path) -> None:
    """应用能独立响应配置端点，并在退出上下文时关闭注入的服务。"""

    service = _TrackingService(engine_factory=lambda task, store: FakeEngine(all_pass_items()))
    config = QualityHttpConfig(root=tmp_path / "checks", max_attempts=3)
    app = create_app(service, config=config)
    assert app.state.quality_service is service

    with TestClient(app) as client:
        response = client.get(f"{_BASE}/config")
        assert response.status_code == 200
        assert response.json() == {"root": str(tmp_path / "checks"), "max_attempts": 3}
        assert not service.closed

    assert service.closed


def test_http_full_flow_create_start_report_list(tmp_path: Path) -> None:
    """走 HTTP 完成创建、查询、启动、轮询、报告与列表的完整质检流程。"""

    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    service = _TrackingService(engine_factory=lambda task, store: FakeEngine(all_pass_items()))
    app = create_app(service, config=QualityHttpConfig(root=root, max_attempts=3))

    with TestClient(app) as client:
        created = client.post(f"{_BASE}/tasks", json={"package": str(package), "auto_start": False})
        assert created.status_code == 201, created.text
        handle = created.json()
        check_id = handle["check_id"]
        assert len(check_id) == 32
        assert handle["state"] == "pending"
        assert handle["check_dir"] == str(root / check_id)

        pending = client.get(f"{_BASE}/tasks/{check_id}")
        assert pending.status_code == 200
        assert pending.json()["state"] == "pending"

        not_ready = client.get(f"{_BASE}/tasks/{check_id}/report")
        assert not_ready.status_code == 409
        assert not_ready.json()["detail"]["code"] == "not_ready"

        started = client.post(f"{_BASE}/tasks/{check_id}/start")
        assert started.status_code == 202, started.text
        assert started.json()["state"] == "queued"

        final = _wait_state(client, check_id, {"done", "failed", "interrupted", "cancelled"})
        assert final["state"] == "done", final
        assert final["attempts"] == 0
        assert final["progress"]["items_done"] == 6

        report_response = client.get(f"{_BASE}/tasks/{check_id}/report")
        assert report_response.status_code == 200, report_response.text
        report = report_response.json()
        assert report["check_id"] == check_id
        assert report["verdict"] == "pass"
        assert report["reproducible"] is False
        assert report["admissible_for_evolution"] is True
        assert report["static"]["skill"]["counts"] == {"pass": 6, "warn": 0, "fail": 0}
        assert report["static"]["operation"]["status"] == "reserved"
        assert report["unresolved"] == []
        assert report["engine"]["kind"] == "fake"
        assert (root / check_id / "report.yaml").is_file()

        listed = client.get(f"{_BASE}/tasks")
        assert listed.status_code == 200
        page = listed.json()
        assert [item["check_id"] for item in page["items"]] == [check_id]
        assert page["items"][0]["state"] == "done"
        assert page["has_more"] is False

    assert service.closed


def test_http_cancel_pending_task(tmp_path: Path) -> None:
    """待启动任务可经 HTTP 显式结束，结束后返回 cancelled。"""

    package = make_package(tmp_path / "pkg")
    service = _TrackingService(engine_factory=lambda task, store: FakeEngine(all_pass_items()))
    app = create_app(service, config=QualityHttpConfig(root=tmp_path / "checks"))

    with TestClient(app) as client:
        handle = client.post(f"{_BASE}/tasks", json={"package": str(package)}).json()
        cancelled = client.post(f"{_BASE}/tasks/{handle['check_id']}/cancel")
        assert cancelled.status_code == 202, cancelled.text
        assert cancelled.json()["state"] == "cancelled"
        again = client.post(f"{_BASE}/tasks/{handle['check_id']}/cancel")
        assert again.status_code == 409
        assert again.json()["detail"]["code"] == "not_ready"
    assert service.closed


def test_http_validation_and_domain_errors(tmp_path: Path) -> None:
    """未知字段被 422 拒绝，缺失定位参数与未知任务保持原错误体与状态码。"""

    package = make_package(tmp_path / "pkg")
    service = _TrackingService(engine_factory=lambda task, store: FakeEngine(all_pass_items()))
    app = create_app(service, config=QualityHttpConfig(root=tmp_path / "checks"))

    with TestClient(app) as client:
        extra = client.post(f"{_BASE}/tasks", json={"package": str(package), "bogus": 1})
        assert extra.status_code == 422
        missing = client.post(f"{_BASE}/tasks", json={})
        assert missing.status_code == 400
        assert missing.json()["detail"]["code"] == "invalid_request"
        absent = client.get(f"{_BASE}/tasks/{'f' * 32}")
        assert absent.status_code == 404
        assert absent.json()["detail"]["code"] == "not_found"
    assert service.closed


def test_cors_headers_are_optional_and_env_driven(tmp_path: Path, monkeypatch: Any) -> None:
    """显式给出或环境变量配置的来源会收到 CORS 头；默认不添加。"""

    service = _TrackingService(engine_factory=lambda task, store: FakeEngine(all_pass_items()))
    config = QualityHttpConfig(root=tmp_path / "checks")

    plain = create_app(service, config=config, cors_origins=())
    with TestClient(plain) as client:
        response = client.get(f"{_BASE}/config", headers={"Origin": "https://example.test"})
        assert "access-control-allow-origin" not in response.headers

    monkeypatch.setenv("GHRAH_QUALITY_CORS_ORIGINS", "https://example.test, https://second.test")
    enabled = create_app(service, config=config)
    with TestClient(enabled) as client:
        response = client.get(f"{_BASE}/config", headers={"Origin": "https://example.test"})
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == "https://example.test"
    assert service.closed
