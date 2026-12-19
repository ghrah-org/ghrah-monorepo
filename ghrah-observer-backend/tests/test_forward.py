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
