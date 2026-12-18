"""核验每个门面路由只转调匹配的下游动作，且保持结果效果。"""

from types import SimpleNamespace

import pytest
from ghrah_core.entity import ActionOutcome, CallContext
from ghrah_core.routing import Action
from ghrah_core.routing.codec import RawArguments
from ghrah_core.routing.facades import (
    AbilityFacade,
    AgentFacade,
    ExecutorFacade,
    MessageFacade,
    ProjectAgentFacade,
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


@pytest.mark.asyncio
async def test_ability_facade_delegates_each_action_once() -> None:
    calls: list[tuple[str, str]] = []

    def catalog_action(name):
        """构造记录同步目录动作的替身方法。"""

        def call(**arguments):
            calls.append(("catalog", name))
            assert arguments == {"x": 1}
            return ActionOutcome({"ok": True})

        return call

    async def import_action(owner, action, arguments):
        """记录导入动作并返回已生效结果。"""
        calls.append(("import", action))
        return ProviderResult({"changed": True}, "EFFECT_OCCURRED")

    catalog = SimpleNamespace(
        **{
            action.value: catalog_action(action.value)
            for action in Action
            if action.value.startswith("catalog_") and action not in IMPORT_ACTIONS
        }
    )
    abilities = SimpleNamespace(catalog=catalog, import_action=import_action)
    arguments = RawArguments({"x": 1})
    for spec in AbilityFacade(abilities).routes():
        calls.clear()
        effect = "EFFECT_OCCURRED" if spec.action in IMPORT_ACTIONS else "NO_EFFECT"
        result = await spec.handler(CallContext.for_test(), arguments)
        assert result == ActionOutcome(
            {"changed": True} if effect == "EFFECT_OCCURRED" else {"ok": True}, effect
        )
        assert calls == [
            ("import", spec.action.value)
            if spec.action in IMPORT_ACTIONS
            else ("catalog", spec.action.value)
        ]


@pytest.mark.asyncio
async def test_agent_and_executor_facades_preserve_action_and_permissions() -> None:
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
    arguments = RawArguments({"id": "a1"})
    for spec in agent_facade.routes():
        calls.clear()
        result = await spec.handler(context, arguments)
        assert result == ActionOutcome({"changed": True}, "EFFECT_OCCURRED")
        if spec.action in CONTROL_ACTIONS:
            assert calls == [(spec.action.value, {"id": "a1"})]
        else:
            assert calls == [("managed", spec.action.value, {"agent_get"}, {"id": "a1"})]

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
        calls.clear()
        result = await spec.handler(context, arguments)
        if spec.action is Action.REGISTER_EXECUTOR:
            assert calls == [("register", "root", {"id": "a1"})]
            assert result == ActionOutcome({"changed": True}, "NO_EFFECT")
        else:
            assert calls == [("lifecycle", spec.action.value, {"id": "a1"})]
            assert result == ActionOutcome({"changed": False}, "NO_EFFECT")


@pytest.mark.asyncio
async def test_project_message_and_room_facades_preserve_action() -> None:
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

    context = CallContext.for_test(principal="alice", caller_domain_id="domain")
    arguments = RawArguments({"k": "v"})
    facades = [
        (
            ProjectAgentFacade(SimpleNamespace(invoke=project_invoke)),
            lambda action: ("project", action, {"k": "v"}),
        ),
        (
            MessageFacade(message_service),
            lambda action: (
                "message",
                "alice",
                message_actions[Action(action)],
                {"k": "v"},
            ),
        ),
        (
            RoomFacade(
                SimpleNamespace(invoke=room_invoke),
                SimpleNamespace(read=asset_read),
            ),
            lambda action: (
                ("assets", "domain", {"k": "v"})
                if action == Action.ROOM_MODEL_ATTACHMENT.value
                else ("room", action, {"k": "v"})
            ),
        ),
    ]
    for facade, expected in facades:
        for spec in facade.routes():
            calls.clear()
            await spec.handler(context, arguments)
            assert calls == [expected(spec.action.value)]
