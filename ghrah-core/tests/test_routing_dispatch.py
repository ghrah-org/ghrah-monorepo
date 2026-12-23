"""核验路由表冻结、DTO 严格解码和契约校验报错。"""

import copy
import re
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest
from ghrah.bootstrap import (
    load_manifest,
    validate_contract,
)
from ghrah.entity import DTO, ActionOutcome, MessageGetVO
from ghrah.project_runtime.core_management import SCHEMES
from ghrah.routing import (
    Action,
    Dispatcher,
    InvalidActionError,
    InvalidArgumentsError,
    RouteNotRegisteredError,
    RouteSpec,
    RoutingError,
    build_routes,
)
from ghrah.routing.codec import (
    decode_input,
    encode_vo,
)


@dataclass(frozen=True, slots=True)
class _MessageDTO(DTO):
    """路由与解码测试使用的最小输入 DTO。"""

    message_id: str


@dataclass(frozen=True, slots=True)
class _NullableDTO(DTO):
    """必填但允许为 null 的输入 DTO。"""

    note: str | None


@dataclass(frozen=True, slots=True)
class _RichDTO(DTO):
    """覆盖必填、可空、容器和默认值的最小输入 DTO。"""

    name: str
    count: int
    enabled: bool = True
    note: str | None = None
    tags: list[str] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)


@pytest.mark.asyncio
async def test_dispatcher_resolves_known_action_and_returns_action_outcome() -> None:
    seen = []

    async def handler(context, dto):
        """记录严格 DTO 并返回中立结果。"""
        seen.append((context.principal, dto))
        return ActionOutcome(MessageGetVO(message_id="m1"), "NO_EFFECT")

    dispatcher = Dispatcher(build_routes([RouteSpec(Action.MESSAGE_GET, _MessageDTO, handler)]))
    result = await dispatcher.dispatch(
        "message_get", SimpleNamespace(principal="alice"), {"message_id": "m1"}
    )
    assert result == ActionOutcome(MessageGetVO(message_id="m1"), "NO_EFFECT")
    assert seen == [("alice", _MessageDTO("m1"))]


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
    spec = RouteSpec(Action.MESSAGE_GET, _MessageDTO, lambda context, dto: None)
    with pytest.raises(ValueError, match="重复注册"):
        build_routes([spec, spec])
    with pytest.raises(TypeError):
        build_routes([("not-an-action", _MessageDTO, lambda context, dto: None)])
    with pytest.raises(TypeError, match="dataclass"):
        build_routes([RouteSpec(Action.MESSAGE_GET, object, lambda context, dto: None)])


def test_decode_input_builds_typed_dto_and_applies_defaults() -> None:
    dto = decode_input(_RichDTO, {"name": "alice", "count": 2})
    assert dto == _RichDTO(name="alice", count=2)
    assert dto.as_wire() == {
        "name": "alice",
        "count": 2,
        "enabled": True,
        "tags": [],
        "metadata": {},
    }
    full = decode_input(
        _RichDTO,
        {
            "name": "alice",
            "count": 2,
            "enabled": False,
            "note": None,
            "tags": ["a"],
            "metadata": {"k": "v"},
        },
    )
    assert full.as_wire() == {
        "name": "alice",
        "count": 2,
        "enabled": False,
        "tags": ["a"],
        "metadata": {"k": "v"},
    }
    assert isinstance(full.tags, list)
    assert type(full.metadata) is dict
    nullable = decode_input(_NullableDTO, {"note": None})
    assert nullable.as_wire() == {"note": None}
    with pytest.raises(InvalidArgumentsError, match="缺少字段: note"):
        decode_input(_NullableDTO, {})


@pytest.mark.parametrize(
    ("arguments", "fragment"),
    [
        (None, "映射"),
        ([], "映射"),
        ("text", "映射"),
        ({1: "value"}, "字符串"),
        ({"name": "alice", "count": 2, "extra": 1}, "未知字段"),
        ({"name": "alice"}, "缺少字段: count"),
        ({"name": "alice", "count": True}, "类型错误: count"),
        ({"name": "alice", "count": "2"}, "类型错误: count"),
        ({"name": 1, "count": 2}, "类型错误: name"),
        ({"name": "alice", "count": 2, "enabled": 1}, "类型错误: enabled"),
        ({"name": "alice", "count": 2, "tags": ("a",)}, "类型错误: tags"),
        ({"name": "alice", "count": 2, "tags": [1]}, "类型错误: tags[0]"),
        ({"name": "alice", "count": 2, "metadata": []}, "类型错误: metadata"),
        ({"name": "alice", "count": 2, "note": 3}, "类型错误: note"),
    ],
)
def test_decode_input_rejects_invalid_arguments_as_invalid_argument(
    arguments: object, fragment: str
) -> None:
    with pytest.raises(InvalidArgumentsError, match=re.escape(fragment)) as error:
        decode_input(_RichDTO, arguments)
    assert error.value.code == "INVALID_ARGUMENT"


def test_decode_input_requires_dataclass_input_type_and_encode_vo_requires_outcome() -> None:
    with pytest.raises(InvalidArgumentsError):
        decode_input(dict, {})
    with pytest.raises(RoutingError) as error:
        encode_vo({"not": "an outcome"})
    assert error.value.code == "INTERNAL_ERROR"
    for raw in (None, {"not": "typed"}):
        with pytest.raises(RoutingError) as untyped:
            encode_vo(ActionOutcome(raw, "NO_EFFECT"))
        assert untyped.value.code == "INTERNAL_ERROR"
    outcome = ActionOutcome(MessageGetVO(message_id="m1"), "NO_EFFECT")
    assert encode_vo(outcome) is outcome


def test_every_action_declares_unique_output_dto_and_roundtrips_wire() -> None:
    """每个动作必须映射到独立 dataclass，扩展字段在解码与回写间保持不变。"""
    from dataclasses import fields, is_dataclass

    from ghrah.entity import VO
    from ghrah.routing.codec import decode_vo
    from ghrah.routing.vo_contract import VO_TYPES
    from ghrah_kernel.mapping import MappingWindow

    assert set(VO_TYPES) == set(Action)
    declarations = [
        declared
        for action, declared in VO_TYPES.items()
        if action is not Action.PROJECT_MODEL_INPUT
    ]
    assert len(set(declarations)) == len(declarations)
    assert all(is_dataclass(declared) and issubclass(declared, VO) for declared in declarations)
    assert VO_TYPES[Action.PROJECT_MODEL_INPUT] is MappingWindow
    for action, declared in VO_TYPES.items():
        if declared is MappingWindow:
            continue
        assert all(item.name not in {"value", "payload"} for item in fields(declared))
        raw = {"future_field": {"nested": True}}
        if action is Action.AGENT_CREATION_GET:
            raw = {"request_id": "req", "state": "absent"}
            with pytest.raises(RoutingError) as invalid:
                decode_vo(action, {**raw, "future_field": True})
            assert invalid.value.code == "INTERNAL_ERROR"
            with pytest.raises(RoutingError) as invalid:
                decode_vo(action, declared("req", "committed", "bad", "live"))
            assert invalid.value.code == "INTERNAL_ERROR"
        result = decode_vo(action, raw)
        assert isinstance(result, declared)
        assert isinstance(result.value if hasattr(result, "value") else result, declared)
        assert result.as_wire() == raw


def test_validate_contract_accepts_runtime_view_and_reports_every_difference() -> None:
    manifest = load_manifest()
    routes = {action: object() for action in Action}
    validate_contract(manifest, SCHEMES, routes)

    broken = copy.deepcopy(manifest)
    broken["providers"]["core-abilities"]["schemes"]["lifecycle"]["actions"] = ["publish_v2"]
    broken["providers"]["core-abilities"]["schemes"]["agent"]["actions"].append("not_an_action")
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
