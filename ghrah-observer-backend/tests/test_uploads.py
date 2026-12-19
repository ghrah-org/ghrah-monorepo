# SPDX-License-Identifier: Apache-2.0
"""以实际发行版的三条路由验证 multipart 输入、阶段预算和原发布补偿。"""

import json
import tomllib
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer
from ghrah_kernel.kernel_client import CallResult
from ghrah_kernel.provider import ProviderFault
from ghrah_observer_backend.registration import parse_route
from ghrah_observer_backend.registry import Publication, Registry
from ghrah_observer_backend.server import application

ROOT = Path(__file__).parents[2]
ROUTES = [
    item
    for source in (
        "examples/subject-project-v2/services/subject.toml",
        "ghrah-core/core-abilities.toml",
    )
    for feature in tomllib.loads((ROOT / source).read_text())["observer"].values()
    for item in feature["routes"].values()
    if "upload" in item
]
TOKEN = "a" * 32
EFFECT = "PROVIDER_REPORTED_EFFECT"


def test_uploads_have_only_stage_budgets():
    assert len(ROUTES) == 3
    for route in ROUTES:
        assert parse_route(route).upload
        for explicit in (1500, 7000):
            with pytest.raises(ProviderFault) as exc:
                parse_route(route | {"timeout_ms": explicit})
            assert exc.value.code == "INVALID_ARGUMENT"


@pytest.fixture(params=ROUTES, ids=lambda desc: desc["action"])
async def upload(request, tmp_path):
    route = parse_route(request.param)
    config = replace(route.upload, max_bytes=32769)
    route = replace(route, upload=config)
    caller = AsyncMock()
    registry = Registry(caller, {})
    pub = Publication("test", "d", "original", "x", tmp_path, "node.js", (route,))
    registry.publications["test"] = pub
    caller.invoke.side_effect = lambda handle, action, args, **kw: action

    async def observe(action, **kwargs):
        value = {"upload_id": TOKEN} if action == route.action else {"ok": True}
        return CallResult(action, "COMPLETED", "DISPATCHED", EFFECT, value, None)

    caller.wait.side_effect = observe
    path = route.path + ("?upload_token=" + TOKEN if config.requires_upload_token else "")
    async with TestClient(TestServer(application(registry, tmp_path))) as client:
        yield client, path, pub, route, caller, registry
    assert pub.inflight == 0
    assert all(item.args[0] == "original" for item in caller.invoke.await_args_list)
    assert caller.close.await_count == caller.invoke.await_count


def form(*files):
    data = FormData()
    for item in files:
        data.add_field("file", item, filename="a.zip")
    return data


async def test_admission_and_exact_limit(upload):
    client, path, _, route, caller, _ = upload
    config = route.upload
    if config.requires_upload_token:
        for query in ("", "?upload_token=1", f"?upload_token={TOKEN}&upload_token={TOKEN}"):
            async with client.post(route.path + query, data=form(b"x")) as response:
                assert response.status == 400
                assert (await response.json())["effect"] == "NOT_DISPATCHED"
    async with client.post(path, data=form(bytes(config.max_bytes + 8193))) as response:
        assert response.status == 413
        assert (await response.json())["effect"] == "NOT_DISPATCHED"
    caller.invoke.assert_not_called()
    async with client.post(path, data=form(bytes(config.max_bytes))) as response:
        assert await response.json() == {"ok": True}
    calls = caller.invoke.await_args_list
    assert [c.args[1] for c in calls] == [route.action, config.append, config.append, config.finish]
    assert calls[0].args[2].get("upload_token") == (TOKEN if config.requires_upload_token else None)
    assert [c.kwargs["timeout_ms"] for c in calls] == [1500, 1500, 1500, 300000]


@pytest.mark.parametrize(
    "failure", ["empty", "extra", "oversize", "replaced", "lost", "bad_id", "append"]
)
async def test_failed_stage_keeps_evidence_and_compensates_only_original(upload, failure, caplog):
    client, path, pub, route, caller, registry = upload
    config = route.upload
    observe = caller.wait.side_effect

    async def wait(action, **kwargs):
        if action == config.abort:
            raise OSError("private-error")
        if failure == "bad_id":
            return CallResult(action, "COMPLETED", "DISPATCHED", EFFECT, {"upload_id": ""}, None)
        if failure == "replaced" and action == config.append:
            registry.publications["test"] = replace(pub, handle="replacement")
        if (failure == "lost" and action == config.finish) or (
            failure == "append" and action == config.append
        ):
            raise TimeoutError
        return await observe(action)

    caller.wait.side_effect = wait
    data = {
        "empty": (b"",),
        "extra": (b"x", b"y"),
        "oversize": (bytes(32770),),
        "replaced": (bytes(32769),),
    }
    async with client.post(path, data=form(*data.get(failure, (b"x",)))) as response:
        payload = await response.json()
        if failure == "lost":
            samples = json.loads((ROOT / "contracts/observer/gateway-errors.json").read_text())
            assert {"status": response.status, "body": payload} in samples
        elif failure == "append":
            assert payload == {"error": "TIMED_OUT", "stage": "append", "effect": "UNKNOWN"}
        else:
            code = {
                "oversize": "TOO_LARGE",
                "bad_id": "PROVIDER_UNAVAILABLE",
                "replaced": "ROUTE_UNAVAILABLE",
            }
            assert payload == {
                "error": code.get(failure, "INVALID_PACKAGE"),
                "effect": EFFECT,
                "stage": "begin" if failure == "bad_id" else "append",
            }
    calls = caller.invoke.await_args_list
    actions = [c.args[1] for c in calls]
    assert actions.count(route.action) == 1
    assert actions.count(config.finish) == int(failure == "lost")
    if failure == "bad_id":
        assert len(calls) == 1
    else:
        assert actions.count(config.abort) == 1
        assert calls[-1].args == ("original", config.abort, {"upload_id": TOKEN})
        assert calls[-1].kwargs == {"timeout_ms": 1500}
        assert config.abort in caplog.text and TOKEN not in caplog.text
        assert "private-error" not in caplog.text
    if failure == "replaced":
        assert actions.count(config.append) == 1


async def test_cancelled_stream_releases_only_this_session():
    import asyncio

    from ghrah_observer_backend.entity.gateway import CallOutcome, ForwardError
    from ghrah_observer_backend.service.upload import transfer

    route = parse_route(ROUTES[0])
    invoked = []

    async def call(action, args, timeout_ms):
        invoked.append(action)
        if action == route.upload.abort:
            raise ForwardError("NOT_FOUND")
        return CallOutcome({"upload_id": TOKEN}, EFFECT)

    async def interrupted():
        yield b"first"
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await transfer(route.action, route.upload, {}, interrupted(), lambda: True, call)
    assert invoked == [route.action, route.upload.append, route.upload.abort]
