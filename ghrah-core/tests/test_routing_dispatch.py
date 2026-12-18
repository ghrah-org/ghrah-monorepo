"""核验路由表冻结、DTO 严格性和契约校验报错。"""

import copy
from types import MappingProxyType, SimpleNamespace

import pytest
from ghrah_core.bootstrap import load_manifest, validate_contract
from ghrah_core.entity import ActionOutcome
from ghrah_core.project_runtime.core_management import SCHEMES
from ghrah_core.routing import (
    Action,
    Dispatcher,
    InvalidActionError,
    InvalidArgumentsError,
    RouteNotRegisteredError,
    RouteSpec,
    RoutingError,
    build_routes,
)
from ghrah_core.routing.codec import RawArguments, decode_input, encode_output


@pytest.mark.asyncio
async def test_dispatcher_resolves_known_action_and_returns_action_outcome() -> None:
    seen = []

    async def handler(context, dto):
        """记录严格 DTO 并返回中立结果。"""
        seen.append((context.principal, dto.values))
        return ActionOutcome({"ok": True}, "NO_EFFECT")

    dispatcher = Dispatcher(build_routes([RouteSpec(Action.MESSAGE_GET, RawArguments, handler)]))
    result = await dispatcher.dispatch(
        "message_get", SimpleNamespace(principal="alice"), {"message_id": "m1"}
    )
    assert result == ActionOutcome({"ok": True}, "NO_EFFECT")
    assert seen == [("alice", MappingProxyType({"message_id": "m1"}))]


@pytest.mark.asyncio
async def test_dispatcher_rejects_unknown_and_unrouted_actions() -> None:
    dispatcher = Dispatcher(build_routes([]))
    with pytest.raises(InvalidActionError) as unknown:
        await dispatcher.dispatch("nope", SimpleNamespace(), {})
    assert unknown.value.code == "NOT_SUPPORTED"
    with pytest.raises(RouteNotRegisteredError) as missing:
        await dispatcher.dispatch("message_get", SimpleNamespace(), {})
    assert missing.value.code == "NOT_SUPPORTED"


def test_build_routes_rejects_duplicate_or_undeclared_action() -> None:
    spec = RouteSpec(Action.MESSAGE_GET, RawArguments, lambda context, dto: None)
    with pytest.raises(ValueError, match="重复注册"):
        build_routes([spec, spec])
    with pytest.raises(TypeError):
        build_routes([("not-an-action", RawArguments, lambda context, dto: None)])


def test_decode_input_requires_mapping_and_encode_output_requires_action_outcome() -> None:
    dto = decode_input(RawArguments, {"k": 1})
    assert isinstance(dto, RawArguments)
    assert isinstance(dto.values, MappingProxyType)
    for invalid in (None, [], "text"):
        with pytest.raises(InvalidArgumentsError) as error:
            decode_input(RawArguments, invalid)
        assert error.value.code == "INVALID_ARGUMENT"
    with pytest.raises(RoutingError) as error:
        encode_output({"not": "an outcome"})
    assert error.value.code == "INTERNAL_ERROR"
    outcome = ActionOutcome(None, "NO_EFFECT")
    assert encode_output(outcome) is outcome


def test_validate_contract_accepts_runtime_view_and_reports_every_difference() -> None:
    manifest = load_manifest()
    routes = {action: object() for action in Action}
    validate_contract(manifest, SCHEMES, routes)

    broken = copy.deepcopy(manifest)
    broken["providers"]["core-abilities"]["schemes"]["lifecycle"]["actions"] = ["publish_v2"]
    broken["providers"]["core-abilities"]["schemes"]["agent"]["actions"].append("not_an_action")
    issues = []
    with pytest.raises(ValueError) as error:
        validate_contract(broken, SCHEMES, routes)
    issues = str(error.value).splitlines()
    assert any("Scheme lifecycle 动作顺序或集合不一致" in line for line in issues)
    assert any("lifecycle.publish_v2" in line for line in issues)
    assert any("TOML 声明了缺失路由的动作: publish_v2" in line for line in issues)
    assert any("agent.not_an_action" in line for line in issues)
    assert any("TOML 声明了缺失路由的动作: publish" in line for line in issues)

    class _ExtraAction:
        """模拟 Action 枚举之外的路由键。"""

        value = "extra_action"

    extra_routes = dict(routes)
    extra_routes[_ExtraAction()] = object()
    with pytest.raises(ValueError, match="路由表存在 TOML 未声明的动作: extra_action"):
        validate_contract(manifest, SCHEMES, extra_routes)
