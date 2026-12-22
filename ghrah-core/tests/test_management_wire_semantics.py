"""通过管理宿主验证显式空值和省略字段的不同效果。"""

from unittest.mock import AsyncMock

import pytest
from ghrah.agent_management import AgentAdmissions, AgentRun
from ghrah.bootstrap import CoreProviderHost
from ghrah.bootstrap.executor import build_executor_service
from ghrah.entity.agent import AgentBranchConfigureDTO, AgentConfigureDTO
from ghrah.entity.management import AgentHistoryStateDTO
from ghrah.entity.messages import MessageSendDTO
from ghrah.legacy.core import open_core
from ghrah.routing.codec import decode_input
from ghrah_kernel.provider import ProviderFault
from test_ability_delegation import (
    _CONTEXT,
    _CONTRACT,
    _INSTANCE,
    _PATH,
    _SCOPE,
    REF,
    _Kernel,
    _offer,
    _payload,
)
from test_core_actions import _context, _dispatcher


@pytest.mark.parametrize(
    ("action", "fields", "code"),
    [
        ("withdraw", {"instance_id": None}, "STALE_AGENT_RUN"),
        ("withdraw", {"agent_id": None}, "STALE_AGENT_RUN"),
        ("withdraw", {"instance_id": None, "agent_id": None}, "STALE_AGENT_RUN"),
        ("withdraw", {"instance_id": "old"}, "STALE_AGENT_RUN"),
        ("admit", {"agent_id": None}, "INVALID_ARGUMENT"),
    ],
)
async def test_invalid_identity_never_stops_run(action, fields, code):
    management = AsyncMock()
    run = AgentRun("agent", "current")
    admissions = AgentAdmissions(None, management, "owner", None)
    admissions._running["dom"] = run
    host = CoreProviderHost(_dispatcher(admissions=admissions))
    with pytest.raises(ProviderFault) as error:
        await host.invoke(_context(), action, {"domain_id": "dom", **fields})
    assert error.value.code == code
    assert admissions._running == {"dom": run}
    management.stop.assert_not_awaited()


async def test_service_and_omitted_instance_keep_existing_meaning():
    management = AsyncMock()
    management.stop.return_value = True
    admissions = AgentAdmissions(None, management, "owner", None)
    host = CoreProviderHost(_dispatcher(admissions=admissions))
    for action in ("admit", "withdraw"):
        reply = await host.invoke(_context(), action, {"service": "shell", "domain_id": "dom"})
        assert reply.reported_effect == "NO_EFFECT"
    run = AgentRun("agent", "current")
    admissions._running["dom"] = run
    with pytest.raises(ProviderFault) as denied:
        await host.invoke(_context(principal="other"), "withdraw", {"domain_id": "dom"})
    assert denied.value.code == "ACCESS_DENIED"
    reply = await host.invoke(_context(), "withdraw", {"domain_id": "dom"})
    assert reply.reported_effect == "EFFECT_OCCURRED"
    management.stop.assert_awaited_once_with(run)


_QUERY = {"contract": _CONTRACT, "query": "publication"}


@pytest.fixture
async def publisher(tmp_path):
    with open_core(tmp_path / "core.db") as core:
        publishers = {"tools": {"path": _PATH, "contract": _CONTRACT, "delegation": _SCOPE}}
        service = build_executor_service(_Kernel(), core.abilities.registry, publishers)
        host = CoreProviderHost(_dispatcher(executor_service=service))
        await host.invoke(_context(), "admit_executor", _INSTANCE)
        await host.invoke(_CONTEXT, "declare_ability", _payload())
        yield host, core.abilities.registry


@pytest.mark.parametrize(
    "args",
    [
        _offer(REF, revision=None),
        _offer(REF, revision=-1),
        _offer(REF, revision=False),
        {**_QUERY, "refs": None},
        {**_QUERY, "expected_revision": None},
        {**_offer(REF), "query": "publication"},
        {**_offer(REF), "query": None},
    ],
)
async def test_bad_registration_does_not_mutate_publication(publisher, args):
    host, registry = publisher
    with pytest.raises(ProviderFault) as error:
        await host.invoke(_CONTEXT, "register_executor", args)
    assert error.value.code == "INVALID_ARGUMENT"
    assert not registry.online(REF)
    result = await host.invoke(_CONTEXT, "register_executor", _QUERY)
    assert result.value == {"revision": 0, "refs": []}


async def test_revision_zero_publication_and_incremental_registration_are_distinct(publisher):
    host, _ = publisher
    args = _offer(REF)
    reply = await host.invoke(_CONTEXT, "register_executor", args)
    assert reply.value == {"revision": 1, "changed": True}
    queried = await host.invoke(_CONTEXT, "register_executor", _QUERY)
    assert queried.value == {"revision": 1, "refs": args["refs"]}
    del args["expected_revision"]
    with pytest.raises(ProviderFault) as error:
        await host.invoke(_CONTEXT, "register_executor", args)
    assert error.value.code == "ACCESS_DENIED"


async def test_omitted_revision_still_registers_incrementally(publisher):
    host, registry = publisher
    args = _offer(REF)
    del args["expected_revision"]
    reply = await host.invoke(_CONTEXT, "register_executor", args)
    assert reply.value == {"changed": True}
    assert registry.online(REF)


def test_other_actions_keep_required_null_and_optional_defaults():
    config = {
        "agent_id": "agent",
        "expected_revision": 0,
        "model_endpoint": None,
        "system_prompt": "",
    }
    assert decode_input(AgentConfigureDTO, config).as_wire() == config
    branch = {
        "agent_id": "agent",
        "branch_id": "branch",
        "configuration": {},
        "expected_head": "head",
        "request_id": "request",
    }
    assert (
        decode_input(AgentBranchConfigureDTO, {**branch, "expected_revision": None}).as_wire()
        == branch
    )
    history = {"agent_id": "agent", "branch_id": "branch"}
    assert decode_input(AgentHistoryStateDTO, {**history, "through": None}).as_wire() == {
        **history,
        "offset": 0,
    }
    message = {"targets": [], "client_request_id": "request"}
    assert decode_input(MessageSendDTO, {**message, "target_turn_id": None}).as_wire() == {
        **message,
        "kind": "request",
        "purpose": "task",
        "text": "",
    }
