# SPDX-License-Identifier: Apache-2.0
"""调用结算与观察引用回收分别验证。"""

import asyncio
from unittest.mock import AsyncMock

import pytest
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import CallResult
from ghrah_kernel.protocol import ErrorRecord
from ghrah_observer_backend.forward import ForwardError, invoke


@pytest.mark.parametrize("cleanup", ["ok", "lost", "remote"])
@pytest.mark.parametrize("outcome", ["success", "refused", "undelivered", "lost", "cancelled"])
async def test_cleanup_preserves_settlement(cleanup: str, outcome: str, caplog) -> None:
    """关闭异常不覆盖已交付的成功、失败、效果证据或任务取消。"""
    caller = AsyncMock()
    caller.invoke.return_value = "private-reference"
    if cleanup == "lost":
        caller.close.side_effect = OSError("private-message")
    if cleanup == "remote":
        caller.close.side_effect = RemoteError(ErrorRecord("STALE_REFERENCE", "private-message"))
    refused = outcome == "refused"
    effect = "PROVIDER_REPORTED_NO_EFFECT" if refused else "PROVIDER_REPORTED_EFFECT"
    receipt = CallResult(
        "private-reference",
        "FAILED" if refused else "COMPLETED",
        "DISPATCHED",
        effect,
        {"saved": True},
        ErrorRecord("TOOL_NAME_CONFLICT", "名称重复") if refused else None,
        "MESSAGE_TOO_LARGE" if outcome == "undelivered" else "DELIVERED",
    )
    caller.wait.return_value = receipt
    if outcome == "lost":
        caller.wait.side_effect = OSError()
    if outcome == "cancelled":
        caller.wait.side_effect = asyncio.CancelledError()

    call = invoke(caller, "private-handle", "save", {"text": "private-content"})
    if outcome == "success":
        assert (await call).value == receipt.value
    elif outcome == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await call
    else:
        with pytest.raises(ForwardError) as caught:
            await call
        exc = caught.value
        expected = {
            "refused": ("TOOL_NAME_CONFLICT", effect, "名称重复"),
            "undelivered": ("MESSAGE_TOO_LARGE", effect, None),
            "lost": ("PROVIDER_UNAVAILABLE", "UNKNOWN", None),
        }
        assert (exc.code, exc.effect, exc.message) == expected[outcome]

    caller.invoke.assert_awaited_once()
    caller.wait.assert_awaited_once()
    caller.close.assert_awaited_once_with("private-reference")
    if cleanup != "ok":
        assert "save" in caplog.text
        assert "private-" not in caplog.text


async def test_wait_timeout_observes_same_invocation() -> None:
    """分段等待只观察一次派发，最终只归还一次引用。"""
    caller = AsyncMock()
    caller.invoke.return_value = "one"
    caller.wait.side_effect = [
        RemoteError(ErrorRecord("WAIT_TIMEOUT", "继续等待")),
        CallResult("one", "COMPLETED", "DISPATCHED", "PROVIDER_REPORTED_EFFECT", 1, None),
    ]
    assert (await invoke(caller, "h", "save", {}, timeout_ms=12000)).value == 1
    caller.invoke.assert_awaited_once()
    assert [item.args for item in caller.wait.await_args_list] == [("one",), ("one",)]
    caller.close.assert_awaited_once_with("one")


async def test_one_budget_includes_dispatch_and_last_short_wait(monkeypatch):
    """派发耗时和分段等待使用同一个截止时间，余量只能用于领取结算。"""
    loop = asyncio.get_running_loop()
    now = loop.time()
    monkeypatch.setattr(loop, "time", lambda: now)

    async def dispatch(*args, **kwargs):
        nonlocal now
        now += 0.25
        return "one"

    async def wait(invocation, *, timeout_ms):
        nonlocal now
        assert invocation == "one"
        now += timeout_ms / 1000
        if now > start + 6:
            pytest.fail("超出总预算仍在继续等待")
        raise RemoteError(ErrorRecord("WAIT_TIMEOUT", "继续等待"))

    start = now
    caller = AsyncMock()
    caller.invoke.side_effect = dispatch
    caller.wait.side_effect = wait
    with pytest.raises(ForwardError) as exc:
        await invoke(caller, "h", "save", {}, timeout_ms=5000)
    assert (exc.value.code, exc.value.effect) == ("TIMED_OUT", "UNKNOWN")
    assert [item.kwargs["timeout_ms"] for item in caller.wait.await_args_list] == [3000, 2250]
    caller.invoke.assert_awaited_once_with("h", "save", {}, timeout_ms=5000)
    caller.close.assert_awaited_once_with("one")


@pytest.mark.parametrize("stage", ["invoke", "wait"])
async def test_stalled_transport_is_bounded(stage):
    caller = AsyncMock()
    caller.invoke.return_value = "one"

    async def stalled(*args, **kwargs):
        await asyncio.Event().wait()

    getattr(caller, stage).side_effect = stalled
    async with asyncio.timeout(2):
        with pytest.raises(ForwardError) as exc:
            await invoke(caller, "h", "save", {}, timeout_ms=1)
    assert (exc.value.code, exc.value.effect) == ("TIMED_OUT", "UNKNOWN")
    caller.invoke.assert_awaited_once()
    assert caller.close.await_count == int(stage == "wait")


@pytest.mark.parametrize("reference", ["one", None])
async def test_submission_failure_respects_reference(reference):
    from ghrah_kernel.rpc_requests import RequestError

    caller = AsyncMock()
    caller.invoke.side_effect = RequestError("MAPPING_DELIVERY_UNKNOWN", reference)
    with pytest.raises(ForwardError) as exc:
        await invoke(caller, "h", "save", {})
    assert exc.value.effect == ("UNKNOWN" if reference else "NOT_DISPATCHED")
    assert caller.rpc.exchange.await_count == int(reference is not None)
    caller.wait.assert_not_called()


@pytest.mark.parametrize(
    "code,status,visible",
    [
        ("CREATION_PAUSED", 409, False),
        ("CREATION_PENDING", 503, True),
        ("TEMPLATE_CONFIG_UNSUPPORTED", 422, True),
        ("UNKNOWN_PROVIDER_CODE", 503, False),
    ],
)
@pytest.mark.parametrize("action", ["project_agent_create", "room_create"])
async def test_creation_error_visibility(action, code, status, visible):
    import json

    from ghrah_observer_backend.http_errors import failure

    caller = AsyncMock()
    caller.invoke.return_value = "i"
    caller.wait.return_value = CallResult(
        "i", "FAILED", "DISPATCHED", "UNKNOWN", None, ErrorRecord(code, "受限消息"), "DELIVERED"
    )
    with pytest.raises(ForwardError) as caught:
        await invoke(caller, "h", action, {}, timeout_ms=3000)
    response = failure(caught.value)
    assert response.status == status
    payload = json.loads(response.body)
    assert payload.get("message") == (
        "受限消息" if visible and action == "project_agent_create" else None
    )
    assert payload["effect"] == "UNKNOWN"
    caller.close.assert_awaited_once()
