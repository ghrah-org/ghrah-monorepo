"""核验每个门面路由使用专属 DTO，且只转调匹配的下游动作并保持结果效果。"""

import types
from dataclasses import fields, is_dataclass
from inspect import signature
from types import SimpleNamespace
from typing import Any, get_args, get_origin, get_type_hints

import pytest
from ghrah.entity import DTO, ActionOutcome, CallContext
from ghrah.entity.agent import AgentCaller
from ghrah.entity.executor import (
    DeclarationResult,
    LifecycleCommand,
    RegisterExecutorCommand,
    RegistrationResult,
)
from ghrah.routing import Action
from ghrah.routing.facades import (
    AbilityFacade,
    AgentFacade,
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
        AbilityFacade(catalog=None, access=None, members=None, importer=None),
        AgentFacade(
            caller=None,
            administrator="root",
            managed_agents=None,
            admissions=SimpleNamespace(admit=None, withdraw=None),
        ),
        ExecutorFacade(SimpleNamespace(), "root", str),
        LifecycleFacade(None, "root"),
        MessageFacade(SimpleNamespace()),
        ProjectAgentFacade(None, None, None, None),
        ProjectInputFacade(SimpleNamespace()),
        RoomFacade(None, None, None),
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

    def record(name):
        def call(*args, **kwargs):
            calls.append((name, args, kwargs))
            return ActionOutcome({"ok": True}, "EFFECT_OCCURRED")

        return call

    access = {
        "ability_bind": "bind",
        "ability_bindings": "binding_snapshot",
        "ability_bindings_replace": "replace_bindings",
        "ability_grant": "grant",
        "ability_host_configure": "configure_host",
        "ability_inspect": "inspect",
        "ability_revoke": "revoke",
        "ability_unbind": "unbind",
        "agent_list": "agent_list",
    }
    catalog = SimpleNamespace(
        **{
            action.value: record(action.value)
            for action in Action
            if action.value.startswith("catalog_") and action not in IMPORT_ACTIONS
        }
    )

    async def finish(*args, **kwargs):
        return record("finish")(*args, **kwargs)

    facade = AbilityFacade(
        catalog=catalog,
        access=SimpleNamespace(**{name: record(name) for name in access.values()}),
        members=SimpleNamespace(update_members=record("update_members")),
        importer=SimpleNamespace(
            status=record("status"),
            begin=record("begin"),
            append=record("append"),
            finish=finish,
            abort=record("abort"),
        ),
    )
    context = CallContext.for_test(principal="alice", caller_domain_id="domain")
    for spec in facade.routes():
        dto = _sample_dto(spec.input_type)
        calls.clear()
        result = await spec.handler(context, dto)
        assert result.effect == "EFFECT_OCCURRED" and result.value.as_wire() == {"ok": True}
        name = spec.action.value
        if spec.action in IMPORT_ACTIONS:
            expected = name.split("_")[-1]
            args = () if expected == "status" else ("domain",)
        else:
            expected = (
                "update_members" if name == "ability_members_update" else access.get(name, name)
            )
            args = ()
        assert calls == [(expected, args, dto.as_wire())]


@pytest.mark.asyncio
async def test_agent_executor_and_lifecycle_facades_preserve_action_and_permissions() -> None:
    calls: list[tuple] = []

    def managed(action):
        def record(caller, request):
            assert caller == AgentCaller("root", frozenset({"agent_get"}), "test-domain")
            calls.append(("managed", action, caller.permissions, request.as_wire()))
            if action == "agent_creation_get":
                return ActionOutcome({"request_id": request.request_id, "state": "absent"})
            return ActionOutcome({"changed": True}, "EFFECT_OCCURRED")

        async def stop(caller, request):
            return record(caller, request)

        return stop if action == "agent_stop" else record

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
        caller=lambda ctx: AgentCaller(
            ctx.principal, frozenset({"agent_get"}), ctx.caller_domain_id
        ),
        administrator="root",
        managed_agents=SimpleNamespace(
            **{
                action.value[6:]: managed(action.value)
                for action in Action
                if action.value.startswith("agent_")
            }
        ),
        admissions=Admissions(),
    )
    context = CallContext.for_test(principal="root")
    for spec in agent_facade.routes():
        dto = _sample_dto(spec.input_type)
        wire = dto.as_wire()
        calls.clear()
        result = await spec.handler(context, dto)
        if spec.action is Action.AGENT_CREATION_GET:
            assert result.effect == "NO_EFFECT"
            assert result.value.as_wire() == {**wire, "state": "absent"}
        else:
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
            return RegistrationResult(True)

        def declare(self, ctx, contract, definition):
            """记录受托宿主声明。"""
            calls.append(("declare", ctx.principal, contract, definition))
            return DeclarationResult("demo.tools", "1.0.0", "digest", True)

        def lifecycle(self, command):
            """记录生命周期动作。"""
            calls.append(("lifecycle", command))
            return False

    executor = ExecutorFacade(Registry(), "root", lambda name: "service/" + name)
    for spec in executor.routes():
        dto = (
            spec.input_type(contract="test", refs=[])
            if spec.action is Action.REGISTER_EXECUTOR
            else _sample_dto(spec.input_type)
        )
        wire = dto.as_wire()
        calls.clear()
        result = await spec.handler(context, dto)
        if spec.action is Action.DECLARE_ABILITY:
            assert calls == [("declare", "root", wire["contract"], wire["definition"])]
            assert result.effect == "EFFECT_OCCURRED"
        elif spec.action is Action.REGISTER_EXECUTOR:
            assert calls == [("register", "root", RegisterExecutorCommand("test", ()))]
            assert result.value.as_wire() == {"changed": True}
            assert result.effect == "NO_EFFECT"
        else:
            assert calls == [
                (
                    "lifecycle",
                    LifecycleCommand(
                        spec.action.value, "service/" + dto.service, dto.domain_id, dto.generation
                    ),
                )
            ]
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

    project_methods = {
        "project_agent_model": ("queries", "model"),
        "project_agent_usage": ("queries", "usage"),
        "project_agent_branch_transcript": ("queries", "branch_transcript"),
        "project_agent_chain_branches": ("manager", "branches"),
        "project_agent_chain_history": ("manager", "history"),
        "project_agent_chain_node": ("manager", "node"),
        "project_agent_chain_topology": ("manager", "topology"),
        "project_agent_chain_turn": ("manager", "turn"),
        "project_agent_ability_list": ("manager", "abilities"),
        "project_agent_chain_fork": ("manager", "fork"),
        "project_agent_branch_configuration": ("manager", "configuration"),
        "project_agent_branch_configure": ("manager", "configure"),
        "project_agent_branch_update": ("manager", "update_branch"),
        "project_agent_branch_compact": ("manager", "compact_branch"),
        "project_agent_branch_compaction_status": ("manager", "branch_compaction_status"),
        "project_agent_branch_default": ("manager", "default_branch"),
        "project_agent_branch_directory": ("queries", "branch_directory"),
        "project_agent_ability_bind": ("abilities", "bind"),
        "project_agent_ability_grant": ("abilities", "grant"),
        "project_agent_ability_revoke": ("abilities", "revoke"),
        "project_agent_ability_unbind": ("abilities", "unbind"),
        "project_agent_ability_update_members": ("manager", "agent_ability_update_members"),
    }
    room_methods = {
        "room_message_append": "append",
        "room_branch_check": "check_branch",
        "room_input_respond": "respond",
        "room_history_archive": "archive",
        "room_transcript_read": "read",
    }
    owners = []

    def record(group, method):
        def call(**arguments):
            calls.append((group, method, arguments))
            return ActionOutcome({"ok": True})

        return call

    def service(group):
        return SimpleNamespace(
            **{name: record(group, name) for obj, name in project_methods.values() if obj == group}
        )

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
        Action.READ_HUMAN_INPUT: "read_human_input",
        Action.RESPOND_HUMAN_INPUT: "respond_human_input",
        Action.MESSAGE_SEND: "message_send",
        Action.MESSAGE_GET: "message_get",
        Action.MESSAGE_SEND_FROM: "message_send_from",
        Action.MESSAGE_GET_SENT: "message_get_sent",
        Action.MESSAGE_COMMIT_MANAGED: "message_commit_managed",
    }

    async def asset_read(owner, arguments):
        """记录附件读取。"""
        calls.append(("assets", owner, arguments))
        return ProviderResult({"data": "x"}, "NO_EFFECT")

    model_inputs = SimpleNamespace(publish=lambda context, raw, offset, target: {"window": True})

    context = CallContext.for_test(principal="alice", caller_domain_id="domain")
    facades = [
        (
            ProjectAgentFacade(
                service("manager"), service("queries"), service("abilities"), owners.append
            ),
            lambda spec, wire: (*project_methods[spec.action.value], wire),
        ),
        (
            MessageFacade(
                message_service,
                SimpleNamespace(
                    read=message_call("read_human_input"),
                    respond=message_call("respond_human_input"),
                ),
            ),
            lambda spec, wire: (
                "message",
                "alice",
                message_actions[Action(spec.action)],
                wire,
            ),
        ),
        (
            RoomFacade(
                SimpleNamespace(**{name: record("room", name) for name in room_methods.values()}),
                SimpleNamespace(read=asset_read),
                owners.append,
            ),
            lambda spec, wire: (
                ("assets", "domain", wire)
                if spec.action == Action.ROOM_MODEL_ATTACHMENT
                else ("room", room_methods[spec.action.value], wire)
            ),
        ),
    ]
    for facade, expected in facades:
        for spec in facade.routes():
            dto = _sample_dto(spec.input_type)
            wire = dto.as_wire()
            calls.clear()
            owners.clear()
            result = await spec.handler(context, dto)
            assert result.effect == "NO_EFFECT"
            needs_owner = isinstance(facade, ProjectAgentFacade) or spec.action in (
                Action.ROOM_MESSAGE_APPEND,
                Action.ROOM_BRANCH_CHECK,
                Action.ROOM_INPUT_RESPOND,
            )
            assert owners == ([wire["agent_id"]] if needs_owner else [])
            assert calls == [expected(spec, wire)]

    project_input = ProjectInputFacade(model_inputs)
    spec = project_input.routes()[0]
    dto = _sample_dto(spec.input_type)
    result = spec.handler(context, dto)
    assert result == ActionOutcome({"window": True}, "NO_EFFECT")
