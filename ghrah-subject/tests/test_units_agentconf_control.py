# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Agentconf 连接配置 REST：脱敏、引用、代次冲突与迁移拒绝。"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread

import pytest
from agentconf import AgentsConfig
from agentconf.catalog import ModelsDevSource
from agentconf.exceptions import CapabilityNotFoundError, CatalogImportError
from agentconf.models.capability_profile import CapabilityProfile
from agentconf.models.secure import reveal
from fastapi import FastAPI
from fastapi.testclient import TestClient

import ghrah.subject.units.agentconf_control as agentconf_control
import ghrah.subject.units.agentconf_endpoint_probe as endpoint_probe
from ghrah.subject.config import SubjectConfig
from ghrah.subject.units.ability_control import register_ability_control_error_handlers
from ghrah.subject.units.agentconf_control import build_agentconf_control_router


def _client(
    path: Path,
    *,
    enabled: bool = True,
    host: str = "testclient",
    token: str | None = None,
) -> TestClient:
    app = FastAPI()
    register_ability_control_error_handlers(app)
    app.include_router(
        build_agentconf_control_router(
            config=SubjectConfig(
                observer_http_api_enabled=enabled,
                observer_http_api_token=token,
                agentconf_db_path=str(path),
            )
        )
    )
    return TestClient(app, client=(host, 50000))


_PROBE_KEY = "saved-secret-probe-key"
_PROBE_ROOT = "/api/v1/agentconf/endpoints"


@pytest.fixture
def model_http() -> Iterator[tuple[ThreadingHTTPServer, list[tuple[str, str | None, object]]]]:
    calls = []
    finished = Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            pass

        def credential(self) -> str | None:
            if self.headers.get("anthropic-version") == "2023-06-01":
                return self.headers.get("x-api-key")
            return self.headers.get("Authorization")

        def reply(self, status: int, body: object) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Upstream-Echo", _PROBE_KEY)
            self.end_headers()
            try:
                self.wfile.write(json.dumps(body).encode())
            except BrokenPipeError, ConnectionResetError:
                pass

        def do_GET(self) -> None:
            calls.append((self.path, self.credential(), None))
            mode = self.path.split("/")[1]
            if mode == "timeout":
                finished.wait(3)
                return
            if mode == "401":
                self.reply(401, {"error": _PROBE_KEY})
            elif mode == "no-models":
                self.reply(404, {"error": _PROBE_KEY})
            elif mode == "oversize":
                self.reply(200, {"data": [{"id": "x" * 4096}]})
            elif mode == "redirect":
                self.send_response(307)
                self.send_header("Location", f"/redirect-target?echo={_PROBE_KEY}")
                self.end_headers()
            else:
                self.reply(200, {"data": [{"id": _PROBE_KEY}]})

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, self.credential(), body))
            if self.path.startswith("/404/"):
                self.reply(404, {"error": _PROBE_KEY})
            else:
                path = self.path.split("?", 1)[0].split("/v1/", 1)[-1]
                field = {
                    "chat/completions": "choices",
                    "embeddings": "data",
                    "messages": "content",
                    "responses": "output",
                }[path]
                self.reply(200, {field: [{"type": "message", "content": _PROBE_KEY}]})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    try:
        yield server, calls
    finally:
        finished.set()
        server.shutdown()
        server.server_close()
        thread.join()


def _save_probe_endpoint(path: Path, base_url: str, *, api_format: str = "openai.responses") -> str:
    with AgentsConfig(path) as cfg:
        cfg.create_provider(
            "gateway", "openai", base_url, api_key=_PROBE_KEY, connection_options={"timeout": 1}
        )
        endpoint = cfg.create_model_endpoint("gateway", "chat", "stored-model", api_format)
    return f"{_PROBE_ROOT}/{endpoint.id}/probe"


@pytest.mark.parametrize(
    ("mode", "statuses", "code", "detail"),
    [
        ("success", ("pass", "pass", "pass", "pass"), None, None),
        ("401", ("pass", "fail", "skip", "skip"), "auth_rejected", "HTTP 401"),
        ("404", ("pass", "pass", "pass", "fail"), "model_not_found", "模型不存在"),
        ("timeout", ("fail", "skip", "skip", "skip"), "timeout", "超时"),
        ("refused", ("fail", "skip", "skip", "skip"), "connection_refused", "拒绝连接"),
        ("no-models", ("pass", "pass", "skip", "pass"), None, None),
        ("oversize", ("pass", "pass", "fail", "pass"), "response_too_large", "大小上限"),
        ("redirect", ("pass", "pass", "fail", "pass"), "upstream_http_error", "HTTP 307"),
    ],
)
def test_saved_endpoint_probe(
    tmp_path: Path,
    model_http: tuple[ThreadingHTTPServer, list[tuple[str, str | None, object]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    statuses: tuple[str, str, str, str],
    code: str | None,
    detail: str | None,
) -> None:
    server, calls = model_http
    port = server.server_port
    if mode == "refused":
        server.shutdown()
        server.server_close()
    if mode == "oversize":
        monkeypatch.setattr(endpoint_probe, "DEFAULT_MAX_RESULT_BYTES", 256)
    path = tmp_path / "config.db"
    url = _save_probe_endpoint(path, f"http://127.0.0.1:{port}/{mode}/v1?echo={_PROBE_KEY}")
    caplog.set_level(logging.DEBUG)
    response = _client(path).post(url)
    assert response.status_code == 200
    report = response.json()
    checks = [report[step] for step in ("net", "auth", "models", "infer")]
    assert tuple(check["status"] for check in checks) == statuses
    assert all(check["detail"] and check["ms"] >= 0 for check in checks)
    assert report["total_ms"] >= max(check["ms"] for check in checks)
    if code is not None:
        assert detail is not None
        assert any(check["code"] == code and detail in check["detail"] for check in checks)
    assert _PROBE_KEY not in response.text
    assert _PROBE_KEY not in caplog.text
    if mode != "refused":
        assert calls[0] == (f"/{mode}/v1/models?echo={_PROBE_KEY}", f"Bearer {_PROBE_KEY}", None)
    if statuses[-1] != "skip":
        assert len(calls) == 2
        assert calls[1] == (
            f"/{mode}/v1/responses?echo={_PROBE_KEY}",
            f"Bearer {_PROBE_KEY}",
            {"model": "stored-model", "input": "Reply with OK.", "max_output_tokens": 32},
        )
    else:
        assert len(calls) <= 1


@pytest.mark.parametrize(
    ("api_format", "prefix", "route", "credential"),
    [
        ("openai.chat_completions", "/v1", "chat/completions", f"Bearer {_PROBE_KEY}"),
        ("openai.embeddings", "/v1", "embeddings", f"Bearer {_PROBE_KEY}"),
        ("anthropic.messages", "", "messages", _PROBE_KEY),
    ],
)
def test_saved_endpoint_probe_uses_endpoint_format(
    tmp_path: Path,
    model_http: tuple[ThreadingHTTPServer, list[tuple[str, str | None, object]]],
    api_format: str,
    prefix: str,
    route: str,
    credential: str,
) -> None:
    server, calls = model_http
    path = tmp_path / "config.db"
    base_url = f"http://127.0.0.1:{server.server_port}/provider{prefix}"
    url = _save_probe_endpoint(path, base_url, api_format=api_format)
    report = _client(path).post(url).json()
    assert report["infer"]["status"] == "pass"
    assert calls[0] == ("/provider/v1/models", credential, None)
    assert calls[1][:2] == (f"/provider/v1/{route}", credential)


def test_saved_endpoint_probe_uses_agentconf_guard(tmp_path: Path) -> None:
    path = tmp_path / "config.db"
    url = _save_probe_endpoint(path, "https://example.invalid", api_format="custom.endpoint")
    client = _client(path, host="192.0.2.1", token="observer-token")
    assert client.post(url).status_code == 403
    assert _client(path, enabled=False).post(url).status_code == 503
    response = client.post(url, headers={"Authorization": "Bearer observer-token"})
    assert response.status_code == 200
    assert all(
        response.json()[step]["status"] == "skip" for step in ("net", "auth", "models", "infer")
    )
    assert _client(path).post(f"{_PROBE_ROOT}/missing/probe").status_code == 404


def test_provider_hides_secrets_and_keeps_masked_options(tmp_path: Path) -> None:
    client = _client(tmp_path / "config.db")
    created = client.post(
        "/api/v1/agentconf/providers",
        json={
            "name": "gateway",
            "provider_type": "openai",
            "base_url": "https://user:secret@example.com/v1",
            "api_key": "sk-test",
            "connection_options": {
                "timeout": 30,
                "default_headers": {"Authorization": "Bearer raw"},
            },
        },
    )
    assert created.status_code == 201
    assert created.headers["location"].endswith(f"/providers/{created.json()['id']}")
    body = created.json()
    assert body["base_url"] == "https://example.com/v1"
    assert body["api_key_configured"] is True
    assert "sk-test" not in created.text
    assert "Bearer raw" not in created.text
    assert body["connection_options"]["timeout"] == 30
    assert body["connection_options"]["default_headers"]["Authorization"] == "**********"

    renamed = client.patch(
        f"/api/v1/agentconf/providers/{body['id']}",
        json={
            "expected_revision": body["revision"],
            "name": "gateway-2",
            "connection_options": body["connection_options"],
        },
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "gateway-2"
    with AgentsConfig(tmp_path / "config.db") as cfg:
        stored = reveal(cfg.get_provider("gateway-2").connection_options)
    assert stored["default_headers"]["Authorization"] == "Bearer raw"
    assert stored["timeout"] == 30


def test_delete_provider_reports_endpoint_references(tmp_path: Path) -> None:
    client = _client(tmp_path / "config.db")
    provider = client.post(
        "/api/v1/agentconf/providers",
        json={
            "name": "gateway",
            "provider_type": "openai",
            "base_url": "https://example.com/v1",
        },
    ).json()
    endpoint = client.post(
        "/api/v1/agentconf/endpoints",
        json={
            "name": "chat-main",
            "provider_name": "gateway",
            "model_name": "actual-model",
            "api_format": "openai.responses",
        },
    )
    assert endpoint.status_code == 201
    blocked = client.request(
        "DELETE",
        f"/api/v1/agentconf/providers/{provider['id']}",
        json={"expected_revision": provider["revision"]},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "resource_in_use"
    assert blocked.json()["error"]["detail"]["references"] == ["chat-main"]


def test_endpoint_resolve_omits_api_key_and_conflict_returns_view(tmp_path: Path) -> None:
    client = _client(tmp_path / "config.db")
    provider = client.post(
        "/api/v1/agentconf/providers",
        json={
            "name": "gateway",
            "provider_type": "openai",
            "base_url": "https://example.com/v1",
            "api_key": "sk-test",
        },
    ).json()
    endpoint = client.post(
        "/api/v1/agentconf/endpoints",
        json={
            "name": "chat-main",
            "provider_name": "gateway",
            "model_name": "actual-model",
            "model_type": "llm",
            "api_format": "openai.responses",
            "capabilities_key": "example-VLA",
        },
    )
    assert endpoint.status_code == 201
    resolved = client.post(f"/api/v1/agentconf/endpoints/{endpoint.json()['id']}/resolve")
    assert resolved.status_code == 200
    preview = resolved.json()
    assert preview["model_name"] == "actual-model"
    assert preview["sdk_hint"] == "openai:openai"
    assert preview["api_key_configured"] is True
    assert preview["metadata_model_key"] == "example-VLA"
    assert "sk-test" not in resolved.text
    listed = client.get("/api/v1/agentconf/endpoints", params={"model_type": "llm"})
    assert [item["name"] for item in listed.json()["endpoints"]] == ["chat-main"]
    stale = client.patch(
        f"/api/v1/agentconf/providers/{provider['id']}",
        json={"expected_revision": 99, "name": "other"},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "conflict"
    assert stale.json()["error"]["detail"]["view"]["name"] == "gateway"


def test_mcp_provider_name_with_slash_and_server_resolve(tmp_path: Path) -> None:
    client = _client(tmp_path / "config.db")
    provider = client.post(
        "/api/v1/agentconf/mcp-providers",
        json={
            "name": "vendor/work-account",
            "vendor": "vendor",
            "api_key": "mcp-secret",
            "default_binding": {
                "target": "http_header",
                "name": "Authorization",
                "value_template": "Bearer {{auth}}",
            },
        },
    )
    assert provider.status_code == 201
    assert "mcp-secret" not in provider.text
    server = client.post(
        "/api/v1/agentconf/mcp-servers",
        json={
            "name": "search",
            "transport": "streamable_http",
            "url": "https://tools.example.com/search/mcp",
            "auth_mode": "provider",
            "provider_id": provider.json()["id"],
            "binding_mode": "inherit",
        },
    )
    assert server.status_code == 201
    resolved = client.post(f"/api/v1/agentconf/mcp-servers/{server.json()['id']}/resolve")
    assert resolved.status_code == 200
    assert resolved.json()["key_configured"] is True
    assert resolved.json()["provider_name"] == "vendor/work-account"
    assert "mcp-secret" not in resolved.text
    blocked = client.request(
        "DELETE",
        f"/api/v1/agentconf/mcp-providers/{provider.json()['id']}",
        json={"expected_revision": provider.json()["revision"]},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "resource_in_use"


def test_capabilities_search_and_disabled_surface(tmp_path: Path) -> None:
    client = _client(tmp_path / "config.db")
    found = client.get(
        "/api/v1/agentconf/capabilities",
        params={"model_type": "llm", "q": "example-VLA"},
    )
    assert found.status_code == 200
    keys = [item["model_key"] for item in found.json()["capabilities"]]
    assert "example-VLA" in keys
    disabled = _client(tmp_path / "other.db", enabled=False)
    status = disabled.get("/api/v1/agentconf/status")
    assert status.status_code == 503
    assert status.json()["error"]["code"] == "capability_unavailable"


def test_old_database_requires_migration(tmp_path: Path) -> None:
    from agentconf.storage.schema_v5 import Database as Schema5

    path = tmp_path / "old.db"
    legacy = Schema5(path)
    legacy.connect()
    assert legacy._connection is not None
    legacy._connection.close()
    legacy._connection = None
    client = _client(path)
    status = client.get("/api/v1/agentconf/status")
    assert status.status_code == 503
    assert status.json()["error"]["code"] == "migration_required"


def test_unknown_field_is_invalid_request(tmp_path: Path) -> None:
    client = _client(tmp_path / "config.db")
    response = client.post(
        "/api/v1/agentconf/providers",
        json={
            "name": "gateway",
            "provider_type": "openai",
            "base_url": "https://example.com/v1",
            "surprise": True,
        },
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_equivalent_public_url_keeps_embedded_userinfo(tmp_path: Path) -> None:
    client = _client(tmp_path / "config.db")
    created = client.post(
        "/api/v1/agentconf/providers",
        json={
            "name": "gateway",
            "provider_type": "openai",
            "base_url": "https://user:secret@example.com/v1/",
        },
    )
    assert created.status_code == 201
    body = created.json()
    kept = client.patch(
        f"/api/v1/agentconf/providers/{body['id']}",
        json={
            "expected_revision": body["revision"],
            "base_url": "HTTPS://Example.COM:443/v1",
        },
    )
    assert kept.status_code == 200
    with AgentsConfig(tmp_path / "config.db") as cfg:
        assert reveal(cfg.get_provider("gateway").base_url) == "https://user:secret@example.com/v1/"
    replaced = client.patch(
        f"/api/v1/agentconf/providers/{body['id']}",
        json={
            "expected_revision": kept.json()["revision"],
            "base_url": "https://other.example/v1",
        },
    )
    assert replaced.status_code == 200
    explicit = client.patch(
        f"/api/v1/agentconf/providers/{body['id']}",
        json={
            "expected_revision": replaced.json()["revision"],
            "base_url": "https://new:secret@example.com/v1",
        },
    )
    assert explicit.status_code == 200
    with AgentsConfig(tmp_path / "config.db") as cfg:
        stored = reveal(cfg.get_provider("gateway").base_url)
    assert stored == "https://new:secret@example.com/v1"


def test_top_level_api_key_mask_is_rejected(tmp_path: Path) -> None:
    client = _client(tmp_path / "config.db")
    provider = client.post(
        "/api/v1/agentconf/providers",
        json={
            "name": "gateway",
            "provider_type": "openai",
            "base_url": "https://example.com/v1",
            "api_key": "sk-test",
        },
    ).json()
    mcp = client.post(
        "/api/v1/agentconf/mcp-providers",
        json={"name": "vendor/work", "api_key": "mcp-secret"},
    ).json()
    masked = client.patch(
        f"/api/v1/agentconf/providers/{provider['id']}",
        json={"expected_revision": provider["revision"], "api_key": "**********"},
    )
    assert masked.status_code == 400
    assert masked.json()["error"]["code"] == "invalid_request"
    mcp_masked = client.patch(
        f"/api/v1/agentconf/mcp-providers/{mcp['id']}",
        json={"expected_revision": mcp["revision"], "api_key": "**********"},
    )
    assert mcp_masked.status_code == 400
    cleared = client.patch(
        f"/api/v1/agentconf/providers/{provider['id']}",
        json={"expected_revision": provider["revision"], "api_key": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["api_key_configured"] is False
    with AgentsConfig(tmp_path / "config.db") as cfg:
        assert reveal(cfg.get_mcp_provider("vendor/work").api_key) == "mcp-secret"
        assert cfg.get_mcp_provider("vendor/work").revision == mcp["revision"]


def _install_source(monkeypatch: pytest.MonkeyPatch, snapshots: list[object]) -> None:
    queue = list(snapshots)

    class Source:
        def __init__(self, *args: object, **kwargs: object) -> None:
            del args, kwargs

        def fetch(self) -> object:
            if len(queue) == 1:
                return queue[0]
            return queue.pop(0)

    monkeypatch.setattr(agentconf_control, "ModelsDevSource", Source)


def _catalog_snapshot(rows: dict[str, str]) -> object:
    payload = {key: {"id": key, "name": name} for key, name in rows.items()}
    return ModelsDevSource.parse(json.dumps(payload).encode())


def test_capability_update_preview_and_apply_keep_local_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.db"
    with AgentsConfig(path) as cfg:
        cfg.catalog_create(
            CapabilityProfile(model_key="ghrah/held", display_name="Held", origin="local")
        )
    snapshot = _catalog_snapshot({"ghrah/held": "Upstream", "ghrah/fresh": "Fresh"})
    _install_source(monkeypatch, [snapshot])
    client = _client(path)
    preview = client.post("/api/v1/agentconf/capabilities/updates/preview")
    assert preview.status_code == 200
    body = preview.json()
    assert "snapshot" not in body
    assert body["source_sha256"] == snapshot.source_sha256
    assert body["added_count"] >= 1
    assert any(item["key"] == "ghrah/held" for item in body["conflicts"])
    with AgentsConfig(path) as cfg:
        with pytest.raises(CapabilityNotFoundError):
            cfg.catalog_get("ghrah/fresh")
    applied = client.post(
        "/api/v1/agentconf/capabilities/updates",
        json={"source_sha256": body["source_sha256"]},
    )
    assert applied.status_code == 200
    assert applied.json()["added_count"] >= 1
    with AgentsConfig(path) as cfg:
        assert cfg.catalog_get("ghrah/fresh").display_name == "Fresh"
        held = cfg.catalog_get("ghrah/held")
        assert held.display_name == "Held"
        assert held.origin == "local"


def test_capability_update_rejects_a_changed_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _catalog_snapshot({"ghrah/layout-a": "A"})
    second = _catalog_snapshot({"ghrah/layout-b": "B"})
    _install_source(monkeypatch, [first, second])
    client = _client(tmp_path / "config.db")
    preview = client.post("/api/v1/agentconf/capabilities/updates/preview")
    assert preview.status_code == 200
    applied = client.post(
        "/api/v1/agentconf/capabilities/updates",
        json={"source_sha256": preview.json()["source_sha256"]},
    )
    assert applied.status_code == 409
    assert applied.json()["error"]["code"] == "catalog_source_changed"
    with AgentsConfig(tmp_path / "config.db") as cfg:
        with pytest.raises(CapabilityNotFoundError):
            cfg.catalog_get("ghrah/layout-a")
        with pytest.raises(CapabilityNotFoundError):
            cfg.catalog_get("ghrah/layout-b")


def test_capability_update_reports_upstream_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Source:
        def __init__(self, *args: object, **kwargs: object) -> None:
            del args, kwargs

        def fetch(self) -> object:
            raise CatalogImportError("models.dev 导入失败: offline")

    monkeypatch.setattr(agentconf_control, "ModelsDevSource", Source)
    client = _client(tmp_path / "config.db")
    response = client.post("/api/v1/agentconf/capabilities/updates/preview")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "catalog_unavailable"
    assert "offline" not in response.json()["error"]["message"]


def test_capability_profile_returns_only_declared_fields(tmp_path: Path) -> None:
    client = _client(tmp_path / "config.db")
    found = client.get(
        "/api/v1/agentconf/capabilities/profile", params={"model_key": "example-VLA"}
    )
    assert found.status_code == 200
    body = found.json()
    assert body["format"] == "ghrah.agentconf-control.capability.v1"
    assert body["model_type"] == "llm"
    assert body["capabilities"]["supports_vision"] is True
    assert body["capabilities"]["max_context_length"] == 1000000
    assert body["capabilities"]["input_modalities"] == ["text", "image"]
    assert "supports_streaming" not in body["capabilities"]
    missing = client.get(
        "/api/v1/agentconf/capabilities/profile", params={"model_key": "missing/model"}
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"
