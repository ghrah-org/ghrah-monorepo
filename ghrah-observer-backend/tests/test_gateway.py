# SPDX-License-Identifier: Apache-2.0
"""用同源 HTTP 复核 Web 与网关共用的失败样例。"""

import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from ghrah_kernel.kernel_client import CallResult
from ghrah_kernel.protocol import ErrorRecord
from ghrah_observer_backend.server import application
from registry_fixture import published

SAMPLES = json.loads(
    (Path(__file__).parents[2] / "contracts/observer/gateway-errors.json").read_text()
)
PATH = "/api/test"


@pytest.fixture
async def gateway(tmp_path):
    registry = await published(
        AsyncMock(),
        tmp_path,
        {"method": "POST", "path": PATH, "action": "save", "request_body_bytes": 16},
    )
    publication, route = registry.route("POST", PATH)
    registry.route = Mock(return_value=(publication, route))
    return registry, publication, TestClient(TestServer(application(registry, tmp_path)))


@pytest.mark.parametrize(
    "failure,status,code",
    [
        ("missing", 404, "ROUTE_UNAVAILABLE"),
        ("withdrawn", 404, "ROUTE_UNAVAILABLE"),
        ("origin", 403, "INVALID_ORIGIN"),
        ("size", 413, "INVALID_ARGUMENT"),
        ("json", 400, "INVALID_ARGUMENT"),
        ("type", 415, "INVALID_ARGUMENT"),
    ],
)
async def test_before_dispatch(gateway, failure, status, code):
    registry, publication, client = gateway
    headers = {"Content-Type": "application/json"}
    if failure == "missing":
        registry.route.return_value = None
    elif failure == "withdrawn":
        registry.route.side_effect = [registry.route.return_value, None]
    elif failure == "origin":
        headers["Origin"] = "https://other.invalid"
    elif failure == "type":
        headers.clear()
    body = {"size": " " * 17, "json": "{"}.get(failure, "{}")
    async with client, client.post(PATH, data=body, headers=headers) as response:
        assert response.status == status
        payload = await response.json()
        assert payload == {"error": code, "effect": "NOT_DISPATCHED"}
        if status in (403, 404, 413):
            assert {"status": status, "body": payload} in SAMPLES
    registry.caller.invoke.assert_not_called()
    assert registry.targets.inflight(publication.publication_id) == 0


@pytest.mark.parametrize(
    "sample",
    [s for s in SAMPLES if s["body"]["effect"] != "NOT_DISPATCHED" and "stage" not in s["body"]],
)
async def test_remote_failures(gateway, sample):
    registry, publication, client = gateway
    body = sample["body"]
    registry.caller.wait.return_value = CallResult(
        "one",
        "FAILED",
        "DISPATCHED",
        body["effect"],
        None,
        ErrorRecord(body["error"], body.get("message", "private")),
    )
    async with client, client.post(PATH) as response:
        assert response.status == sample["status"]
        assert await response.json() == body
    registry.caller.invoke.assert_awaited_once()
    assert registry.targets.inflight(publication.publication_id) == 0


async def test_encoding_error_retains_reported_effect(gateway):
    registry, publication, client = gateway
    registry.caller.wait.return_value = CallResult(
        "one",
        "COMPLETED",
        "DISPATCHED",
        "PROVIDER_REPORTED_EFFECT",
        float("nan"),
        None,
    )
    async with client, client.post(PATH) as response:
        assert response.status == 502
        assert await response.json() == {
            "error": "PROTOCOL_ERROR",
            "effect": "PROVIDER_REPORTED_EFFECT",
        }
    registry.caller.invoke.assert_awaited_once()
    assert registry.targets.inflight(publication.publication_id) == 0
