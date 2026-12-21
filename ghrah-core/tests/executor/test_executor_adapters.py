"""桥接层测试：Kernel 回执与受信组件回调在边界正确翻译为实体。"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from ghrah.adapters.catalog.component_tools import ComponentToolsCatalog
from ghrah.adapters.kernel.executor_runtime import KernelExecutorRuntime
from ghrah.entity import (
    ApprovalGrant,
    ExecutionReply,
    ExecutionRequest,
    ExecutorInstance,
    ManagedAddress,
    PlanRequest,
    PublisherPackage,
    ToolReference,
)
from ghrah.legacy.ability.component_tools import ComponentAbility
from ghrah.legacy.ability.component_tools import ExecutorInstance as NativeInstance
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.tool_approval import ApprovedPlan
from ghrah.ports import (
    ExecutorPortError,
    ExecutorWaitTimeoutError,
)
from ghrah_kernel.client import RemoteError
from ghrah_kernel.protocol import ErrorRecord

ADDRESS = ManagedAddress(
    "agent-1", "instance-1", None, "branch-1", "delivery-1", "turn-1", 1, 2, 0, "binding-1"
)
REF = ToolReference("pkg", "1.0.0", "tool")


def _native_address() -> ManagedCallAddress:
    """组件域地址，与中性地址逐字段相同。"""
    return ManagedCallAddress(
        "agent-1", "instance-1", None, "branch-1", "delivery-1", "turn-1", 1, 2, 0, "binding-1"
    )


class _Tools:
    """记录目录适配器调用的组件目录替身。"""

    def __init__(self):
        self.calls = []
        self.execute = None
        self.plan = None

    def admitted(self, principal):
        """只接纳一个主体。"""
        return NativeInstance(principal, "dom", 1) if principal == "p" else None

    def approval_kind(self, ref):
        """只有 b 成员需要审批。"""
        return "hitl" if ref.member == "b" else None

    def register_definition(self, source, raw, *, definition_path):
        """记录组件定义登记。"""
        self.calls.append(("definition", source, raw, definition_path))
        return True

    def register(self, instance, contract, refs, execute, plan):
        """保存组件侧回调。"""
        self.execute, self.plan = execute, plan
        self.calls.append(("register", instance, contract, refs))
        return True

    def admit(self, instance):
        """记录接纳。"""
        self.calls.append(("admit", instance))
        return True

    def withdraw(self, instance):
        """记录撤回。"""
        self.calls.append(("withdraw", instance))
        return True


@pytest.mark.asyncio
async def test_catalog_adapter_translates_entities_and_component_callbacks() -> None:
    """目录适配器双向翻译实例、引用、地址、批准与回调结果。"""
    tools = _Tools()
    catalog = ComponentToolsCatalog(tools)

    assert catalog.admitted("p") == ExecutorInstance("p", "dom", 1)
    assert catalog.admitted("nobody") is None
    assert catalog.approval_kind(ToolReference("pkg", "1.0.0", "b")) == "hitl"
    assert catalog.admit(ExecutorInstance("p", "dom", 1)) is True
    assert catalog.withdraw(ExecutorInstance("p", "dom", 2)) is True
    assert tools.calls[0] == ("admit", NativeInstance("p", "dom", 1))
    assert tools.calls[1] == ("withdraw", NativeInstance("p", "dom", 2))

    package = PublisherPackage(
        "pkg", "1.0.0", "sha256:abc", "/defs/pkg.yaml", ("a",), (("b", "hitl"),)
    )
    catalog.register_definition("p", "contract", package, b"raw")
    _, source, raw, definition_path = tools.calls[-1]
    assert source == ComponentAbility(
        "pkg", "1.0.0", "sha256:abc", "p", "contract", ("a",), (("b", "hitl"),)
    )
    assert raw == b"raw" and definition_path == Path("/defs/pkg.yaml")

    requests, plans, authorized = [], [], []

    async def execute(request):
        """记录中性执行请求并返回结果。"""
        requests.append(request)
        return {"ok": True}

    async def plan(request):
        """记录中性计划请求并返回计划。"""
        plans.append(request)
        return {"plan_id": "plan-1"}

    assert (
        catalog.register(ExecutorInstance("p", "dom", 1), "contract", (REF,), execute, plan) is True
    )
    assert tools.calls[-1] == (
        "register",
        NativeInstance("p", "dom", 1),
        "contract",
        (ToolRef("pkg", "1.0.0", "tool"),),
    )
    approval = ApprovedPlan("plan-1", 99)

    def approve() -> None:
        """记录组件回调触发的授权动作。"""
        authorized.append(True)

    result = await tools.execute(
        ToolRef("pkg", "1.0.0", "tool"), _native_address(), {"path": "x"}, approval, approve
    )
    assert result == {"ok": True}
    request = requests[0]
    assert request.tool == REF and request.address == ADDRESS
    assert request.arguments == {"path": "x"}
    assert request.approval == ApprovalGrant("plan-1", 99)
    request.authorize()
    assert authorized == [True]

    assert await tools.plan(ToolRef("pkg", "1.0.0", "tool"), _native_address(), {"path": "x"}) == {
        "plan_id": "plan-1"
    }
    assert isinstance(plans[0], PlanRequest)
    assert plans[0].tool == REF and plans[0].address == ADDRESS


class _Caller:
    """记录 Kernel 调用并返回可配置回执或错误的客户端替身。"""

    def __init__(self):
        self.opened = []
        self.invokes = []
        self.waited = []
        self.cancelled = []
        self.closed = []
        self.reply = SimpleNamespace(
            delivery_status="DELIVERED",
            effect_evidence="PROVIDER_REPORTED_EFFECT",
            value={"ok": True},
            error=None,
        )
        self.wait_error = None
        self.close_error = None

    async def open_receipt(self, path, **kwargs):
        """返回指向指定域的句柄回执。"""
        self.opened.append((path, kwargs["actions"]))
        return {"handle_id": "h-1", "domain_id": "dom", "contract": "contract"}

    async def invoke(self, handle, action, payload):
        """记录调用动作与线上载荷。"""
        self.invokes.append((handle, action, payload))
        return "inv-1"

    async def wait(self, invocation):
        """返回配置的回执或抛出配置错误。"""
        self.waited.append(invocation)
        if self.wait_error is not None:
            raise self.wait_error
        return self.reply

    async def cancel(self, invocation):
        """记录取消请求。"""
        self.cancelled.append(invocation)

    async def close(self, handle):
        """记录关闭并可按配置失败。"""
        self.closed.append(handle)
        if self.close_error is not None:
            raise self.close_error


@pytest.mark.asyncio
async def test_kernel_runtime_adapter_wire_payload_reply_and_error_mapping() -> None:
    """Kernel 适配器输出精确线上载荷，并把回执和异常译回端口契约。"""
    caller = _Caller()
    runtime = KernelExecutorRuntime(caller)

    opened = await runtime.open("/executor/shell", ["execute", "plan"])
    assert (opened.handle_id, opened.domain_id, opened.contract) == ("h-1", "dom", "contract")
    assert caller.opened == [("/executor/shell", ["execute", "plan"])]

    approval = ApprovalGrant("plan-1", 99)
    request = ExecutionRequest(REF, ADDRESS, {"path": "x"}, approval, lambda: None)
    assert await runtime.invoke("h-2", "execute", request) == "inv-1"
    assert caller.invokes[-1] == (
        "h-2",
        "execute",
        {
            "ref": {"package": "pkg", "version": "1.0.0", "member": "tool"},
            "address": {
                "agent_id": "agent-1",
                "instance_id": "instance-1",
                "room_id": None,
                "branch_id": "branch-1",
                "delivery_id": "delivery-1",
                "turn_id": "turn-1",
                "generation": 1,
                "model_step": 2,
                "position": 0,
                "binding_id": "binding-1",
            },
            "arguments": {"path": "x"},
            "approval": {"plan_id": "plan-1", "expires_at": 99},
        },
    )
    plan_request = PlanRequest(REF, ADDRESS, {"path": "x"})
    await runtime.invoke("h-3", "plan", plan_request)
    assert "approval" not in caller.invokes[-1][2]

    assert await runtime.wait("inv-1") == ExecutionReply(
        "DELIVERED", "PROVIDER_REPORTED_EFFECT", {"ok": True}
    )
    caller.reply = SimpleNamespace(
        delivery_status="FAILED",
        effect_evidence="NOT_DISPATCHED",
        value=None,
        error=SimpleNamespace(code="DENIED", message="no"),
    )
    assert await runtime.wait("inv-1") == ExecutionReply(
        "FAILED", "NOT_DISPATCHED", error_code="DENIED", error_message="no"
    )

    caller.wait_error = RemoteError(ErrorRecord("WAIT_TIMEOUT", "slow"))
    with pytest.raises(ExecutorWaitTimeoutError):
        await runtime.wait("inv-1")
    caller.wait_error = RemoteError(ErrorRecord("OFFLINE", "down"))
    with pytest.raises(ExecutorPortError):
        await runtime.wait("inv-1")

    await runtime.cancel("inv-1")
    assert caller.cancelled == ["inv-1"]
    await runtime.close("h-4")
    assert caller.closed == ["h-4"]
    caller.close_error = OSError("gone")
    with pytest.raises(ExecutorPortError):
        await runtime.close("h-5")
