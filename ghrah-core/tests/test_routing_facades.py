"""核验每个门面路由使用专属 DTO，且只转调匹配的下游动作并保持结果效果。"""

import types
from dataclasses import fields, is_dataclass
from inspect import signature
from types import SimpleNamespace
from typing import Any, get_args, get_origin, get_type_hints

import pytest
from ghrah.entity import DTO, ActionOutcome, CallContext
from ghrah.routing import Action
from ghrah.routing.facades import (
    AbilityFacade,
    AgentFacade,
    AuthorityFacade,
    ExecutorFacade,
    LifecycleFacade,
    MessageFacade,
    ProjectAgentFacade,
    ProjectInputFacade,
    RoomFacade,
)
from ghrah_kernel.provider import ProviderResult

IMPORT_ACTIONS = {
    Action.CATALOG_IMPORT_STATUS,
    Action.IMPORT_BEGIN,
    Action.IMPORT_APPEND,
    Action.IMPORT_FINISH,
    Action.IMPORT_ABORT,
}
CONTROL_ACTIONS = {Action.ADMIT, Action.WITHDRAW}


def _sample_value(annotation: Any, name: str) -> Any:
    """按 DTO 字段类型生成一个合法测试值。"""
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (types.UnionType,) or origin is not None and str(origin) == "typing.Union":
        for option in args:
            if option is not type(None):
                return _sample_value(option, name)
    if annotation is Any or annotation is object:
        return {"raw": True}
    if origin is list or annotation is list:
        return []
    if origin is dict or annotation is dict:
        return {"k": "v"}
    if annotation is memoryview:
        return memoryview(b"window")
    if annotation is bool:
        return True
    if annotation is int:
        return 1
    if annotation is float:
        return 1.5
    if annotation is str:
        return f"test-{name}"
    if isinstance(annotation, type) and is_dataclass(annotation):
        return _sample_dto(annotation)
    return {"k": "v"}


def _sample_dto(dto_type: type[Any]) -> Any:
    """按路由声明的输入 DTO 构造完整样本。"""
    hints = get_type_hints(dto_type)
    values = {
        field.name: _sample_value(hints.get(field.name, Any), field.name)
        for field in fields(dto_type)
        if field.init
    }
    return dto_type(**values)


@pytest.mark.asyncio
async def test_all_facade_routes_declare_unique_typed_input_dtos() -> None:
    """每个路由必须声明 DTO 子类，且不能复用其他动作的输入类型。"""
    context = CallContext.for_test(principal="root", caller_domain_id="domain")
    facades = [
        AbilityFacade(
            SimpleNamespace(
                catalog=SimpleNamespace(
                    **{
                        action.value: (lambda **kwargs: ActionOutcome({"ok": True}))
                        for action in Action
                        if action.value.startswith("catalog_") and action not in IMPORT_ACTIONS
                    }
                ),
                import_action=lambda owner, action, arguments: ProviderResult(
                    {"changed": True}, "EFFECT_OCCURRED"
                ),
            )
        ),
        AuthorityFacade(
            SimpleNamespace(refresh_packages=lambda *args: None, invoke=lambda *args: None),
            lambda: (),
        ),
        AgentFacade(
            identities=SimpleNamespace(grant=lambda *args: {"allowed_actions": ["agent_get"]}),
            config={"administrator": "root"},
            service="svc",
            agent_provider=SimpleNamespace(invoke=None),
            admissions=SimpleNamespace(admit=None, withdraw=None),
        ),
        ExecutorFacade(SimpleNamespace(), {"administrator": "root"}),
        LifecycleFacade(None, "root"),
        MessageFacade(SimpleNamespace()),
        ProjectAgentFacade(SimpleNamespace()),
        ProjectInputFacade(SimpleNamespace()),
        RoomFacade(SimpleNamespace(), SimpleNamespace()),
    ]
    seen: dict[type[Any], Action] = {}
    all_actions: set[Action] = set()
    for facade in facades:
        for spec in facade.routes():
            assert issubclass(spec.input_type, DTO)
            assert spec.input_type not in seen, (spec.action, seen.get(spec.input_type))
            seen[spec.input_type] = spec.action
            all_actions.add(spec.action)
            arguments = list(signature(spec.handler).parameters.values())[-1]
            assert arguments.annotation is spec.input_type
            sample = _sample_dto(spec.input_type)
            assert isinstance(sample.as_wire(), dict)
    assert all_actions == set(Action)
    assert context.principal == "root"


@pytest.mark.asyncio
async def test_ability_facade_delegates_each_action_once() -> None:
    calls: list[tuple] = []

    def catalog_action(name):
        """构造记录同步目录动作的替身方法。"""

        def call(**arguments):
            calls.append(("catalog", name, arguments))
            return ActionOutcome({"ok": True})

        return call

    async def import_action(owner, action, arguments):
        """记录导入动作并返回已生效结果。"""
        calls.append(("import", owner, action, arguments))
        return ProviderResult({"changed": True}, "EFFECT_OCCURRED")

    catalog = SimpleNamespace(
        **{
            action.value: catalog_action(action.value)
            for action in Action
            if action.value.startswith("catalog_") and action not in IMPORT_ACTIONS
        }
    )
    abilities = SimpleNamespace(catalog=catalog, import_action=import_action)
    context = CallContext.for_test(principal="alice", caller_domain_id="domain")
    for spec in AbilityFacade(abilities).routes():
        dto = _sample_dto(spec.input_type)
        wire = dto.as_wire()
        calls.clear()
        effect = "EFFECT_OCCURRED" if spec.action in IMPORT_ACTIONS else "NO_EFFECT"
        result = await spec.handler(context, dto)
        assert result.effect == effect
        assert result.value.as_wire() == (
            {"changed": True} if effect == "EFFECT_OCCURRED" else {"ok": True}
        )
        assert calls == [
            ("import", "domain", spec.action.value, wire)
            if spec.action in IMPORT_ACTIONS
            else ("catalog", spec.action.value, wire)
        ]


@pytest.mark.asyncio
async def test_agent_executor_and_lifecycle_facades_preserve_action_and_permissions() -> None:
    calls: list[tuple] = []

    class Identities:
        """返回固定授权的身份服务替身。"""

        def grant(self, principal, kind, service):
            """记录授权查询并给出许可集合。"""
            assert (principal, kind, service) == ("root", "system", "svc")
            return {"allowed_actions": ["agent_get"]}

    async def managed(principal, action, arguments, *, permissions):
        """记录受管 Agent 调用。"""
        calls.append(("managed", action, permissions, arguments))
        return ProviderResult({"changed": True}, "EFFECT_OCCURRED")

    class Admissions:
        """记录接纳与撤回。"""

        async def admit(self, arguments):
            """记录接纳参数。"""
            calls.append(("admit", arguments))
            return ProviderResult({"changed": True}, "EFFECT_OCCURRED")

        async def withdraw(self, arguments):
            """记录撤回参数。"""
            calls.append(("withdraw", arguments))
            return ProviderResult({"changed": True}, "EFFECT_OCCURRED")

    agent_facade = AgentFacade(
        identities=Identities(),
        config={"administrator": "root"},
        service="svc",
        agent_provider=SimpleNamespace(invoke=managed),
        admissions=Admissions(),
    )
    context = CallContext.for_test(principal="root")
    for spec in agent_facade.routes():
        dto = _sample_dto(spec.input_type)
        wire = dto.as_wire()
        calls.clear()
        result = await spec.handler(context, dto)
        assert result.effect == "EFFECT_OCCURRED"
        assert result.value.as_wire() == {"changed": True}
        if spec.action in CONTROL_ACTIONS:
            assert calls == [(spec.action.value, wire)]
        else:
            assert calls == [("managed", spec.action.value, {"agent_get"}, wire)]

    class Registry:
        """记录执行器登记与生命周期动作。"""

        async def register(self, ctx, args):
            """记录登记并返回变更标记。"""
            calls.append(("register", ctx.principal, args))
            return True

        def lifecycle(self, action, args):
            """记录生命周期动作。"""
            calls.append(("lifecycle", action, args))
            return False

    executor = ExecutorFacade(Registry(), {"administrator": "root"})
    for spec in executor.routes():
        dto = _sample_dto(spec.input_type)
        wire = dto.as_wire()
        calls.clear()
        result = await spec.handler(context, dto)
        if spec.action is Action.REGISTER_EXECUTOR:
            assert calls == [("register", "root", wire)]
            assert result.value.as_wire() == {"changed": True}
            assert result.effect == "NO_EFFECT"
        else:
            assert calls == [("lifecycle", spec.action.value, wire)]
            assert result.value.as_wire() == {"changed": False}
            assert result.effect == "NO_EFFECT"

    published: list[dict[str, Any]] = []

    async def publish(arguments):
        """记录已发布的生命周期载荷。"""
        published.append(arguments)
        return ProviderResult({"url": "http://example.test"}, "EFFECT_OCCURRED")

    lifecycle = LifecycleFacade(publish, "root")
    spec = lifecycle.routes()[0]
    dto = _sample_dto(spec.input_type)
    result = await spec.handler(context, dto)
    assert published == [dto.as_wire()]
    assert result.effect == "EFFECT_OCCURRED"
    assert result.value.as_wire() == {"url": "http://example.test"}


@pytest.mark.asyncio
async def test_project_message_room_and_input_facades_preserve_action() -> None:
    calls: list[tuple] = []

    def project_invoke(action, arguments):
        """记录同步项目 Agent 调用。"""
        calls.append(("project", action, arguments))
        return ProviderResult({"ok": True}, "NO_EFFECT")

    def message_call(action):
        """记录消息应用服务的具体方法调用。"""

        def call(principal, **arguments):
            """返回旧信封形状以核验门面归一化。"""
            calls.append(("message", principal, action, arguments))
            return ProviderResult({"ok": True}, "NO_EFFECT")

        return call

    message_service = SimpleNamespace(
        **{
            name: message_call(action)
            for name, action in {
                "send": "message_send",
                "get": "message_get",
                "send_from": "message_send_from",
                "get_sent": "message_get_sent",
                "commit": "message_commit_managed",
            }.items()
        }
    )
    message_actions = {
        Action.MESSAGE_SEND: "message_send",
        Action.MESSAGE_GET: "message_get",
        Action.MESSAGE_SEND_FROM: "message_send_from",
        Action.MESSAGE_GET_SENT: "message_get_sent",
        Action.MESSAGE_COMMIT_MANAGED: "message_commit_managed",
    }

    def room_invoke(action, arguments):
        """记录房间调用。"""
        calls.append(("room", action, arguments))
        return ProviderResult({"ok": True}, "NO_EFFECT")

    async def asset_read(owner, arguments):
        """记录附件读取。"""
        calls.append(("assets", owner, arguments))
        return ProviderResult({"data": "x"}, "NO_EFFECT")

    model_inputs = SimpleNamespace(publish=lambda context, raw, offset, target: {"window": True})

    context = CallContext.for_test(principal="alice", caller_domain_id="domain")
    facades = [
        (
            ProjectAgentFacade(SimpleNamespace(invoke=project_invoke)),
            lambda spec, wire: ("project", spec.action.value, wire),
        ),
        (
            MessageFacade(message_service),
            lambda spec, wire: (
                "message",
                "alice",
                message_actions[Action(spec.action)],
                wire,
            ),
        ),
        (
            RoomFacade(
                SimpleNamespace(invoke=room_invoke),
                SimpleNamespace(read=asset_read),
            ),
            lambda spec, wire: (
                ("assets", "domain", wire)
                if spec.action == Action.ROOM_MODEL_ATTACHMENT
                else ("room", spec.action.value, wire)
            ),
        ),
    ]
    for facade, expected in facades:
        for spec in facade.routes():
            dto = _sample_dto(spec.input_type)
            wire = dto.as_wire()
            calls.clear()
            await spec.handler(context, dto)
            assert calls == [expected(spec, wire)]

    project_input = ProjectInputFacade(model_inputs)
    spec = project_input.routes()[0]
    dto = _sample_dto(spec.input_type)
    result = spec.handler(context, dto)
    assert result == ActionOutcome({"window": True}, "NO_EFFECT")
