"""核验工具执行服务的授权复核、受管路由、异常包装与按需调用边界。"""

import asyncio
from typing import Any

import pytest
from ghrah.legacy.ability.records import (
    BoundTool,
    GrantDecision,
    ToolRef,
    ToolSpec,
)
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.tool_approval import ApprovedPlan
from ghrah.legacy.errors import CoreError
from ghrah.service.ability import ToolExecutionService

REF = ToolRef("pkg", "1.0.0", "echo")
BOUND = BoundTool("binding", "echo", REF, ToolSpec("echo", "回显"))
RUN = AgentRun("agent", "instance")
ADDRESS = ManagedCallAddress(
    "agent", "instance", None, "branch", "delivery", "turn", 1, 1, 0, "binding"
)
APPROVAL = ApprovedPlan("plan-1", 10**12)


class _Port:
    """以内存开关模拟授权、受管装配与各执行入口，并记录调用顺序。"""

    def __init__(self) -> None:
        """初始化允许执行但未装配任何处理器的运行态。"""
        self.calls: list[Any] = []
        self.binding = True
        self.explain_allowed = True
        self.managed = True
        self.trusted = True
        self.transactional = False
        self.component = False
        self.hosted = None
        self.hosted_valid = True
        self.raw = None
        self.missing: str | None = None

    def require_run(self, run: AgentRun) -> None:
        """记录运行可用性检查。"""
        self.calls.append(("require_run", run.agent_id))

    def binding_current(self, agent_id: str, tool: Any, *, managed: bool) -> bool:
        """记录绑定与别名身份复核。"""
        self.calls.append(("binding_current", agent_id, managed))
        return self.binding

    def explain(self, agent_id: str, ref: Any) -> GrantDecision:
        """记录授权解释并返回可切换的决定。"""
        self.calls.append(("explain", agent_id, ref))
        return GrantDecision(self.explain_allowed, "admin" if self.explain_allowed else None)

    def managed_declarable(self, ref: Any) -> bool:
        """记录受管声明检查。"""
        self.calls.append(("managed_declarable", ref))
        return self.managed

    def trusted_managed(self, ref: Any) -> bool:
        """记录可信入口检查。"""
        self.calls.append(("trusted_managed", ref))
        return self.trusted

    def transactional_action(self, ref: Any) -> bool:
        """记录事务动作检查。"""
        self.calls.append(("transactional_action", ref))
        return self.transactional

    def component_declares(self, ref: Any) -> bool:
        """记录活动组件声明检查。"""
        self.calls.append(("component_declares", ref))
        return self.component

    async def execute_component(
        self, ref: Any, address: Any, arguments: dict[str, Any], *, approval: Any, authorize: Any
    ) -> Any:
        """记录组件执行请求并先运行授权回调。"""
        self.calls.append(("execute_component", ref, address, arguments, approval))
        authorize()
        return {"component": "ok"}

    def hosted_handler(self, ref: Any) -> Any:
        """记录并返回受管宿主处理器。"""
        self.calls.append(("hosted_handler", ref))
        return self.hosted

    def hosted_current(self, ref: Any, handler: Any) -> bool:
        """记录受管宿主处理器身份复核。"""
        self.calls.append(("hosted_current", ref))
        return self.hosted_valid

    def raw_handler(self, ref: Any) -> Any:
        """记录并返回旧包或宿主直接装配的处理器。"""
        self.calls.append(("raw_handler", ref))
        return self.raw

    def require_bound_member(self, agent_id: str, ref: Any) -> None:
        """记录成员完整性检查并模拟缺失问题。"""
        self.calls.append(("require_bound_member", agent_id, ref))
        if self.missing is not None:
            raise CoreError(
                "BOUND_MEMBER_MISSING", f"绑定的能力成员缺失：{ref.member}（{self.missing}）"
            )


def test_execute_checks_claim_and_live_binding_before_legacy_dispatch() -> None:
    """旧处理器执行前先检查领取凭据、运行实例、精确绑定与参数编码。"""

    async def scenario() -> None:
        port = _Port()

        async def handler(run: AgentRun, payload: dict[str, Any]) -> Any:
            port.calls.append(("handler", run.agent_id, payload))
            return {"echo": payload["value"]}

        port.raw = handler
        outcome = await ToolExecutionService(port).execute(
            RUN,
            BOUND,
            {"value": "你好"},
            check_claim=lambda: port.calls.append("claim"),
        )

        assert outcome == {"echo": "你好"}
        assert port.calls == [
            "claim",
            ("require_run", "agent"),
            ("binding_current", "agent", False),
            ("raw_handler", REF),
            ("handler", "agent", {"value": "你好"}),
        ]

    asyncio.run(scenario())


def test_execute_rejects_stale_binding_without_dispatching_legacy_handler() -> None:
    """领取凭据通过但绑定已失效时拒绝执行，处理器不得被取得。"""

    async def scenario() -> None:
        port = _Port()
        port.binding = False
        port.raw = lambda *_: pytest.fail("失效绑定不应取得处理器")
        with pytest.raises(CoreError) as denied:
            await ToolExecutionService(port).execute(
                RUN, BOUND, {}, check_claim=lambda: port.calls.append("claim")
            )

        assert denied.value.code == "ABILITY_DENIED"
        assert "工具绑定已失效" in str(denied.value)
        assert port.calls == [
            "claim",
            ("require_run", "agent"),
            ("binding_current", "agent", False),
        ]

    asyncio.run(scenario())


def test_execute_reports_missing_or_invalid_handler_inputs() -> None:
    """缺少旧处理器、参数非对象及处理器异常分别映射到稳定错误码。"""

    async def scenario() -> None:
        service = ToolExecutionService(_Port())
        with pytest.raises(CoreError) as unavailable:
            await service.execute(RUN, BOUND, {})
        assert unavailable.value.code == "TOOL_UNAVAILABLE"
        assert "当前宿主没有该工具的执行入口" in str(unavailable.value)

        port = _Port()
        port.raw = lambda *_: pytest.fail("非法参数不应触达处理器")
        with pytest.raises(CoreError) as invalid:
            await ToolExecutionService(port).execute(RUN, BOUND, ["坏参数"])  # type: ignore[arg-type]
        assert invalid.value.code == "INVALID_TOOL_JSON"
        assert "工具调用参数必须是 JSON 对象" in str(invalid.value)

    asyncio.run(scenario())


def test_execute_wraps_handler_failures_and_preserves_core_errors() -> None:
    """普通异常包装为 TOOL_FAILED 并保留原因，领域错误保持原样。"""

    async def scenario() -> None:
        port = _Port()

        async def boom(run: AgentRun, payload: dict[str, Any]) -> Any:
            raise ValueError("原始故障")

        port.raw = boom
        with pytest.raises(CoreError) as failed:
            await ToolExecutionService(port).execute(RUN, BOUND, {})
        assert failed.value.code == "TOOL_FAILED"
        assert "工具执行失败" in str(failed.value)
        assert isinstance(failed.value.__cause__, ValueError)

        async def denied(run: AgentRun, payload: dict[str, Any]) -> Any:
            raise CoreError("KEEP_ME", "领域错误")

        port.raw = denied
        with pytest.raises(CoreError) as kept:
            await ToolExecutionService(port).execute(RUN, BOUND, {})
        assert kept.value.code == "KEEP_ME"

    asyncio.run(scenario())


def test_managed_component_requires_address_and_rechecks_binding_before_effect() -> None:
    """组件声明走受管运行时，缺调用地址时拒绝，执行前再次复核授权。"""

    async def scenario() -> None:
        port = _Port()
        port.component = True
        port.raw = lambda *_: pytest.fail("组件成员不应回退旧处理器")
        service = ToolExecutionService(port)

        with pytest.raises(CoreError) as missing:
            await service.execute(RUN, BOUND, {"value": 1}, managed=True, approval=APPROVAL)
        assert missing.value.code == "ABILITY_DENIED"
        assert "组件工具执行缺少受管调用地址" in str(missing.value)

        port.calls.clear()
        outcome = await service.execute(
            RUN,
            BOUND,
            {"value": 1},
            managed=True,
            address=ADDRESS,
            approval=APPROVAL,
            check_claim=lambda: port.calls.append("claim"),
        )

        assert outcome == {"component": "ok"}
        assert port.calls == [
            "claim",
            ("require_run", "agent"),
            ("binding_current", "agent", True),
            ("managed_declarable", REF),
            ("trusted_managed", REF),
            ("transactional_action", REF),
            ("component_declares", REF),
            ("execute_component", REF, ADDRESS, {"value": 1}, APPROVAL),
            "claim",
            ("require_run", "agent"),
            ("binding_current", "agent", True),
        ]

    asyncio.run(scenario())


def test_managed_hosted_path_passes_invocation_and_detects_reassembly() -> None:
    """受管宿主处理器取得原调用编号，并在发出效果前核对处理器未被替换。"""

    async def scenario() -> None:
        port = _Port()

        async def hosted(run: AgentRun, payload: dict[str, Any], invocation: Any) -> Any:
            port.calls.append(("hosted", invocation.call_id, invocation.address))
            invocation.authorize()
            return {"value": payload["value"]}

        port.hosted = hosted
        service = ToolExecutionService(port)

        outcome = await service.execute(
            RUN,
            BOUND,
            {"value": "已装配"},
            managed=True,
            address=ADDRESS,
            approval=APPROVAL,
            tool_call_id="call-1",
        )
        assert outcome == {"value": "已装配"}
        assert port.calls == [
            ("require_run", "agent"),
            ("binding_current", "agent", True),
            ("managed_declarable", REF),
            ("trusted_managed", REF),
            ("transactional_action", REF),
            ("component_declares", REF),
            ("hosted_handler", REF),
            ("hosted", "call-1", ADDRESS),
            ("require_run", "agent"),
            ("binding_current", "agent", True),
            ("hosted_current", REF),
        ]

        port.calls.clear()
        port.hosted_valid = False
        with pytest.raises(CoreError) as reassembled:
            await service.execute(
                RUN,
                BOUND,
                {"value": "已装配"},
                managed=True,
                address=ADDRESS,
                approval=APPROVAL,
                tool_call_id="call-2",
            )
        assert reassembled.value.code == "TOOL_UNAVAILABLE"
        assert "受管来源已重新装配" in str(reassembled.value)

        port.calls.clear()
        with pytest.raises(CoreError) as missing_id:
            await service.execute(
                RUN, BOUND, {"value": 1}, managed=True, address=ADDRESS, approval=APPROVAL
            )
        assert missing_id.value.code == "ABILITY_DENIED"
        assert "执行端口缺少原领取或调用编号" in str(missing_id.value)

    asyncio.run(scenario())


def test_managed_rejects_transactional_or_untrusted_entries() -> None:
    """事务动作不能绕过轮次结算入口，未装配可信入口的成员不能直接执行。"""

    async def scenario() -> None:
        service = ToolExecutionService(_Port())
        port = _Port()
        service = ToolExecutionService(port)
        port.transactional = True
        with pytest.raises(CoreError) as transactional:
            await service.execute(RUN, BOUND, {}, managed=True, address=ADDRESS, approval=APPROVAL)
        assert transactional.value.code == "ABILITY_DENIED"
        assert "专用结算入口" in str(transactional.value)

        port.transactional = False
        port.trusted = False
        with pytest.raises(CoreError) as untrusted:
            await service.execute(RUN, BOUND, {}, managed=True, address=ADDRESS, approval=APPROVAL)
        assert untrusted.value.code == "TOOL_UNAVAILABLE"
        assert "受管工具的执行入口不可用" in str(untrusted.value)

    asyncio.run(scenario())


def test_on_demand_requires_live_grant_and_forwards_managed_execution() -> None:
    """按需调用在发出效果前重查授权，随后沿原受管入口执行。"""

    async def scenario() -> None:
        port = _Port()
        port.component = True
        service = ToolExecutionService(port)

        async def deny() -> None:
            port.explain_allowed = False
            with pytest.raises(CoreError) as denied:
                await service.execute_on_demand(
                    RUN,
                    REF,
                    {"value": 1},
                    address=ADDRESS,
                    approval=APPROVAL,
                    authorize_call=lambda: port.calls.append("authorize_call"),
                    tool_call_id="call-1",
                )
            assert denied.value.code == "ABILITY_DENIED"
            assert "按需调用目标未获授权" in str(denied.value)
            assert port.calls == [
                "authorize_call",
                ("require_run", "agent"),
                ("explain", "agent", REF),
            ]

        await deny()

        port.calls.clear()
        port.explain_allowed = True
        outcome = await service.execute_on_demand(
            RUN,
            REF,
            {"value": 2},
            address=ADDRESS,
            approval=APPROVAL,
            authorize_call=lambda: port.calls.append("authorize_call"),
            tool_call_id="call-2",
        )
        assert outcome == {"component": "ok"}
        assert port.calls == [
            "authorize_call",
            ("require_run", "agent"),
            ("explain", "agent", REF),
            ("managed_declarable", REF),
            ("trusted_managed", REF),
            ("transactional_action", REF),
            ("component_declares", REF),
            ("execute_component", REF, ADDRESS, {"value": 2}, APPROVAL),
            "authorize_call",
            ("require_run", "agent"),
            ("explain", "agent", REF),
        ]

    asyncio.run(scenario())


def test_execute_granted_rechecks_grant_and_member_then_invokes_raw_handler() -> None:
    """直接授予以外的路径按授权、成员完整性顺序复核后再调用旧处理器。"""

    async def scenario() -> None:
        port = _Port()

        async def handler(run: AgentRun, payload: dict[str, Any]) -> Any:
            port.calls.append(("handler", payload))
            return {"granted": True}

        port.raw = handler
        service = ToolExecutionService(port)

        port.explain_allowed = False
        with pytest.raises(CoreError) as denied:
            await service.execute_granted(RUN, REF, {"value": 1})
        assert denied.value.code == "ABILITY_DENIED"
        assert "能力成员授权已失效" in str(denied.value)
        assert ("raw_handler", REF) not in port.calls

        port.calls.clear()
        port.explain_allowed = True
        port.missing = "可执行实现未装配"
        with pytest.raises(CoreError) as missing:
            await service.execute_granted(RUN, REF, {"value": 1})
        assert missing.value.code == "BOUND_MEMBER_MISSING"
        assert "可执行实现未装配" in str(missing.value)
        assert ("raw_handler", REF) not in port.calls

        port.calls.clear()
        port.missing = None
        outcome = await service.execute_granted(RUN, REF, {"value": 2})
        assert outcome == {"granted": True}
        assert port.calls == [
            ("require_run", "agent"),
            ("explain", "agent", REF),
            ("require_bound_member", "agent", REF),
            ("raw_handler", REF),
            ("handler", {"value": 2}),
        ]

    asyncio.run(scenario())
