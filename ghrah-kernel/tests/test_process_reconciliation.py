# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""核对协商、待确认退出与普通监督者的迟到启动。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.process_reconciliation import EXIT_ACK, ExitConfirmations, Launch
from ghrah_kernel.supervisor import ServiceSpec, Supervisor


@pytest.mark.parametrize(("offer", "selection"), [(False, True), (True, False), (True, True)])
async def test_exit_ack_requires_offer_and_selection(offer, selection):
    client = KernelClient(AsyncMock())
    meta = {"proc_handle": "p", **({EXIT_ACK: True} if selection else {})}
    client._request = AsyncMock(return_value=SimpleNamespace(meta=meta))
    await client.hello("test", requires_ns_root=False, accept_exit_ack=offer)
    assert (client._request.await_args.kwargs.get(EXIT_ACK) is True) == offer
    assert ExitConfirmations(client).enabled == (offer and selection)


def domain(service, key, name, reaped=False):
    return {
        "service_key": service,
        "spawn_key": key,
        "domain_id": name,
        "state": "stopped" if reaped else "starting",
        "schemes": {},
        "reaped": reaped,
        "exit_code": 0 if reaped else None,
    }


async def test_supervisor_does_not_adopt_foreign_spawn_or_retry_before_resolution():
    client = AsyncMock()
    supervisor = Supervisor(
        client,
        [ServiceSpec("names", "namespace"), ServiceSpec("test", "app", restart="always")],
        {"namespace": [], "app": []},
    )

    async def lost(*args, spawn_key, **kwargs):
        client.process_snapshot.return_value = {
            "domains": [domain("other", spawn_key, "foreign")],
            "policy_requests": [],
        }
        raise TimeoutError("unknown")

    client.spawn.side_effect = lost
    result = await supervisor.start_service("test")
    assert result["phase"] == "Failed" and "无法确认" in result["error"]
    await supervisor.reconcile()
    client.kill.assert_not_awaited()
    with pytest.raises(RuntimeError, match="无法确认"):
        await supervisor.start_service("test")
    client.spawn.assert_awaited_once()
    key = client.spawn.await_args.kwargs["spawn_key"]
    client.process_snapshot.return_value["domains"].append(domain("test", key, "mine"))
    client.kill.return_value = domain("test", key, "mine", True)
    await supervisor.reconcile()
    client.kill.assert_awaited_once_with("mine")
    assert supervisor.view("test")["phase"] == "Backoff"
    await supervisor.stop_service("test")
    client.process_snapshot.return_value["domains"][-1] = client.kill.return_value
    await supervisor.reconcile()
    client.kill.assert_awaited_once()
    assert supervisor.view("test")["phase"] == "Stopped"


def test_ambiguous_or_replaced_domain_fails_closed():
    launch = Launch("worker", "key")
    first = domain("worker", "key", "first")
    second = domain("worker", "key", "second")
    with pytest.raises(RuntimeError, match="多个域"):
        launch.find({"domains": [first, second]})
    with pytest.raises(RuntimeError, match="不匹配"):
        launch.find({"domains": [second]}, "first")


async def test_exit_ack_rejects_wrong_receipt_and_retains_evidence():
    client = AsyncMock()
    client.session = {"proc_handle": "p"}
    client.exit_ack_enabled = True
    exits = ExitConfirmations(client)
    launch = Launch("worker", "key")
    status = domain("worker", "key", "mine", True)
    exits.cleaned(launch, status)
    snapshot = {"domains": [status], "policy_requests": []}
    client.call.return_value = {"confirmed": True, "domain_id": "foreign"}
    with pytest.raises(RuntimeError, match="回执不匹配"):
        await exits.flush(snapshot)
    assert "mine" in exits.pending


async def test_missing_history_only_retries_previously_submitted_exit():
    client = AsyncMock()
    client.session = {"proc_handle": "p"}
    client.exit_ack_enabled = True
    exits = ExitConfirmations(client)
    launch = Launch("worker", "key")
    status = domain("worker", "key", "mine", True)
    exits.cleaned(launch, status)
    missing = {"domains": [], "policy_requests": []}
    await exits.flush(missing)
    client.call.assert_not_awaited()
    receipt = {"domain_id": "mine", "service_key": "worker", "spawn_key": "key", "confirmed": True}
    client.call.side_effect = [TimeoutError(), TimeoutError(), receipt]
    with pytest.raises(TimeoutError):
        await exits.flush({"domains": [status], "policy_requests": []})
    await exits.flush(missing)
    assert not exits.pending
    assert client.call.await_args_list == [client.call.await_args] * 3


async def test_supervisor_recovers_registration_after_exit_and_retries_failed_close():
    client = AsyncMock()
    supervisor = Supervisor(
        client, [ServiceSpec("names", "namespace")], {"namespace": [{"name": "ns"}]}
    )
    state = supervisor.states["names"]
    state.unconfirmed = Launch("names", "start")
    state.kernel = domain("names", "start", "original", True) | {"schemes": {"ns": "s"}}
    client.register.return_value = {**state.kernel, "scheme_handles": {"ns": "r", "other": "t"}}
    client.close.side_effect = [None, TimeoutError, None]
    with pytest.raises(TimeoutError):
        await supervisor._kill_current(state)
    assert state.handled_exit is None
    await supervisor._kill_current(state)
    assert state.handled_exit == "original"
    client.register.assert_awaited_once_with("original", [{"name": "ns"}], "initial")
    assert [call.args[0] for call in client.close.await_args_list] == ["r", "t", "t"]
    client.kill.assert_not_awaited()
