"""用假端口验证执行器登记、计划探测、受管效果与取消，不依赖 Kernel 或数据库。"""

import asyncio
from collections import deque

import pytest
from ghrah.entity import (
    ApprovalGrant,
    CallerIdentity,
    ExecutionReply,
    ExecutionRequest,
    ExecutorInstance,
    LifecycleCommand,
    ManagedAddress,
    OpenedHandle,
    PlanRequest,
    PublisherPackage,
    PublisherRegistration,
    PublisherTarget,
    RegisterExecutorCommand,
    ToolReference,
)
from ghrah.legacy.errors import CoreError
from ghrah.ports import (
    ExecutorPortError,
    ExecutorWaitTimeoutError,
)
from ghrah.ports.executor import ExecutorRequestError
from ghrah.service.executor import (
    EXECUTE,
    PLAN,
    ExecutorService,
)

PRINCIPAL = "ghrah.shell.service"
CONTRACT = "ghrah.shell/v1"
REF = ToolReference("ghrah.shell", "0.1.0", "execute")


class _Catalog:
    """记录定义与登记回调的受信目录替身。"""

    def __init__(self, instance, approval_kinds=None):
        """按给定活动实例与审批成员构造。"""
        self.instance = instance
        self.approval_kinds = approval_kinds or {}
        self.definitions = []
        self.registrations = []
        self.admit_calls = []
        self.withdraw_calls = []

    def admitted(self, principal):
        """只返回同主体的活动实例。"""
        if self.instance is not None and self.instance.principal == principal:
            return self.instance
        return None

    def revision(self, instance):
        """只允许读取当前代次的修订。"""
        assert self.instance == instance
        return 0

    def requires_plan(self, ref):
        """按核准的执行方式决定是否探测计划。"""
        return ref in self.approval_kinds

    def effectful(self, ref):
        """模拟目录核定的副作用。"""
        return ref in self.approval_kinds

    def register_definition(self, principal, contract, package, raw):
        """记录发行版定义登记。"""
        self.definitions.append((principal, contract, package, raw))

    def register(self, instance, contract, refs, execute, plan):
        """保存服务构造的回调供测试直接驱动。"""
        self.registrations.append((instance, contract, refs, execute, plan))
        return True

    def admit(self, instance):
        """记录接纳实例。"""
        self.admit_calls.append(instance)
        return True

    def withdraw(self, instance):
        """记录撤回实例。"""
        self.withdraw_calls.append(instance)
        return True


class _Runtime:
    """模拟执行器运行时端口的打开、调用、等待与取消。"""

    def __init__(self, replies=(), *, domain="dom", contract=CONTRACT):
        """配置句柄域、契约与待返回回执队列。"""
        self.replies = deque(replies)
        self.domain = domain
        self.contract = contract
        self.open_calls = []
        self.invokes = []
        self.closed = []
        self.cancelled = []
        self.wait_calls = 0
        self.wait_timeouts = 0
        self.wait_error = None
        self.invoke_error = None
        self.block = None
        self.wait_started = asyncio.Event()
        self._handles = 0

    async def open(self, path, actions):
        """返回匹配域与契约的句柄并记录请求动作。"""
        self.open_calls.append((path, list(actions)))
        self._handles += 1
        return OpenedHandle(f"probe-{self._handles}", self.domain, self.contract)

    async def invoke(self, handle, action, call):
        """记录调用载荷并返回递增调用句柄。"""
        if self.invoke_error is not None:
            raise self.invoke_error
        self.invokes.append((handle, action, call))
        return f"inv-{len(self.invokes)}"

    async def wait(self, invocation):
        """先消费配置超时，再在阻塞模式下等待取消或返回回执。"""
        self.wait_calls += 1
        if self.block is not None:
            self.wait_started.set()
            await self.block.wait()
        if self.wait_timeouts:
            self.wait_timeouts -= 1
            raise ExecutorWaitTimeoutError("still running")
        if self.wait_error is not None:
            raise self.wait_error
        return self.replies.popleft()

    async def cancel(self, invocation):
        """记录运行时取消请求。"""
        self.cancelled.append(invocation)

    async def close(self, handle):
        """记录句柄关闭。"""
        self.closed.append(handle)


class _Definitions:
    """按路径返回固定字节的定义读取替身。"""

    def __init__(self, files):
        self.files = files
        self.paths = []

    def read_bytes(self, path):
        """记录读取路径并返回内容。"""
        self.paths.append(path)
        return self.files[path]


def _publishers(*refs: ToolReference, approval_kinds=None) -> tuple[PublisherRegistration, ...]:
    """构造发行版核定配置，按需带审批成员。"""
    approval_kinds = approval_kinds or {}
    package = PublisherPackage(
        package="ghrah.shell",
        version="0.1.0",
        digest="sha256:abc",
        definition="/defs/shell.yaml",
        readonly=tuple(ref.member for ref in refs if ref not in approval_kinds),
        approvals=tuple((ref.member, kind) for ref, kind in approval_kinds.items()),
    )
    return (
        PublisherRegistration(
            principal=PRINCIPAL,
            target=PublisherTarget(path="/executor/shell", contract=CONTRACT, packages=(package,)),
        ),
    )


def _service(
    *, replies=(), approval_kind=None, runtime=None, instance="default"
) -> tuple[ExecutorService, _Catalog, _Runtime, _Definitions]:
    """构造带假端口的服务；默认含指定审批成员。"""
    if instance == "default":
        instance = ExecutorInstance(PRINCIPAL, "dom", 1)
    catalog = _Catalog(instance, {REF: approval_kind} if approval_kind else {})
    runtime = runtime if runtime is not None else _Runtime(replies)
    definitions = _Definitions({"/defs/shell.yaml": b"raw-definition"})
    service = ExecutorService(
        catalog=catalog,
        runtime=runtime,
        definitions=definitions,
        publishers=_publishers(REF, approval_kinds={REF: approval_kind} if approval_kind else {}),
    )
    return service, catalog, runtime, definitions


def _address() -> ManagedAddress:
    """构造一个合法的受管调用地址。"""
    return ManagedAddress(
        agent_id="agent-1",
        instance_id="instance-1",
        room_id=None,
        branch_id="branch-1",
        delivery_id="delivery-1",
        turn_id="turn-1",
        generation=1,
        model_step=1,
        position=0,
        binding_id="binding-1",
    )


def _request(approval=None) -> ExecutionRequest:
    """构造受管执行请求，可带批准凭据。"""
    return ExecutionRequest(REF, _address(), {"path": "x"}, approval, lambda: None)


def _command() -> RegisterExecutorCommand:
    """构造单个成员的登记命令。"""
    return RegisterExecutorCommand(CONTRACT, (REF,))


def test_constructor_reads_definitions_and_lifecycle_only_touches_configured_principals() -> None:
    """服务启动装载核定定义，生命周期按主体转发或忽略。"""
    service, catalog, _, definitions = _service()

    assert definitions.paths == ["/defs/shell.yaml"]
    assert catalog.definitions[0][0:2] == (PRINCIPAL, CONTRACT)
    assert catalog.definitions[0][2].definition == "/defs/shell.yaml"
    assert catalog.definitions[0][3] == b"raw-definition"
    assert (
        service.lifecycle(LifecycleCommand("admit_executor", "ghrah.other.service", "dom", 1))
        is False
    )
    assert catalog.admit_calls == []
    admitted = LifecycleCommand("admit_executor", PRINCIPAL, "dom", 2)
    withdrawn = LifecycleCommand("withdraw_executor", PRINCIPAL, "dom", 2)
    assert service.lifecycle(admitted) is True
    assert service.lifecycle(withdrawn) is True
    assert catalog.admit_calls == [ExecutorInstance(PRINCIPAL, "dom", 2)]
    assert catalog.withdraw_calls == [ExecutorInstance(PRINCIPAL, "dom", 2)]


@pytest.mark.asyncio
async def test_register_rejects_wrong_caller_before_contract_and_probe() -> None:
    """未接纳主体、错误调用域或错误契约都在打开端口前被拒绝。"""
    service, catalog, runtime, _ = _service()
    command = _command()

    for caller in (
        CallerIdentity("ghrah.other.service", "dom"),
        CallerIdentity(PRINCIPAL, "other-domain"),
    ):
        with pytest.raises(CoreError) as caught:
            await service.register(caller, command)
        assert caught.value.code == "ACCESS_DENIED"
        assert str(caught.value) == "执行器调用域未获接纳"

    with pytest.raises(CoreError) as caught:
        await service.register(
            CallerIdentity(PRINCIPAL, "dom"), RegisterExecutorCommand("wrong", (REF,))
        )
    assert (caught.value.code, str(caught.value)) == ("ACCESS_DENIED", "执行器契约与核定配置不符")
    assert runtime.open_calls == []
    assert catalog.registrations == []


@pytest.mark.asyncio
async def test_register_without_approval_probes_execute_and_registers_no_plan() -> None:
    """普通工具只探测 execute 动作且不提供 plan 回调。"""
    service, catalog, runtime, _ = _service()
    caller = CallerIdentity(PRINCIPAL, "dom")

    assert (await service.register(caller, _command())).as_wire() == {"changed": True}

    assert runtime.open_calls == [("/executor/shell", [EXECUTE])]
    assert runtime.closed == ["probe-1"]
    instance, contract, refs, execute, plan = catalog.registrations[0]
    assert (instance, contract, refs) == (ExecutorInstance(PRINCIPAL, "dom", 1), CONTRACT, (REF,))
    assert callable(execute) and plan is None


@pytest.mark.asyncio
async def test_approved_registration_probes_plan_and_routes_wire_values_for_callbacks() -> None:
    """需审批成员探测 execute+plan；执行回调转交批准，计划回调不带批准。"""
    reply = ExecutionReply("DELIVERED", "PROVIDER_REPORTED_EFFECT", {"ok": True})
    plan_reply = ExecutionReply("DELIVERED", "PROVIDER_REPORTED_NO_EFFECT", {"plan_id": "plan-1"})
    service, catalog, runtime, _ = _service(
        replies=[reply, plan_reply], approval_kind="tool_approval"
    )
    caller = CallerIdentity(PRINCIPAL, "dom")

    assert (await service.register(caller, _command())).as_wire() == {"changed": True}
    assert runtime.open_calls == [("/executor/shell", [EXECUTE, PLAN])]
    assert runtime.closed == ["probe-1"]
    _, _, _, execute, plan = catalog.registrations[0]
    assert plan is not None

    authorized = []
    approval = ApprovalGrant("plan-1", 123)
    request = ExecutionRequest(
        REF, _address(), {"path": "x"}, approval, lambda: authorized.append(True)
    )
    assert await execute(request) == {"ok": True}
    assert authorized == [True]
    assert runtime.open_calls[1:] == [("/executor/shell", [EXECUTE])]
    execute_invoke = runtime.invokes[0]
    assert execute_invoke[0] == "probe-2" and execute_invoke[1] == EXECUTE
    assert execute_invoke[2] is request
    assert await plan(PlanRequest(REF, _address(), {"path": "x"})) == {"plan_id": "plan-1"}
    plan_invoke = runtime.invokes[1]
    assert plan_invoke[0] == "probe-3" and plan_invoke[1] == PLAN
    plan_call = plan_invoke[2]
    assert isinstance(plan_call, PlanRequest) and plan_call.address == _address()
    assert runtime.open_calls == [
        ("/executor/shell", [EXECUTE, PLAN]),
        ("/executor/shell", [EXECUTE]),
        ("/executor/shell", [PLAN]),
    ]
    assert runtime.closed == ["probe-1", "inv-1", "probe-2", "inv-2", "probe-3"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("approval", "reply", "expected"),
    [
        (
            ApprovalGrant("plan-1", 123),
            ExecutionReply("DELIVERED", "PROVIDER_REPORTED_EFFECT", {"ok": True}),
            {"ok": True},
        ),
        (
            ApprovalGrant("plan-1", 123),
            ExecutionReply("DELIVERED", "NOT_DISPATCHED", error_code="DENIED", error_message="no"),
            ("DENIED", "no"),
        ),
        (
            ApprovalGrant("plan-1", 123),
            ExecutionReply(
                "FAILED", "PROVIDER_REPORTED_NO_EFFECT", error_code="CUSTOM", error_message="bad"
            ),
            ("CUSTOM", "bad"),
        ),
        (
            ApprovalGrant("plan-1", 123),
            ExecutionReply(
                "FAILED",
                "PROVIDER_REPORTED_NO_EFFECT",
                error_code="PROVIDER_UNAVAILABLE",
                error_message="off",
            ),
            ("TOOL_UNAVAILABLE", "off"),
        ),
        (
            ApprovalGrant("plan-1", 123),
            ExecutionReply("DELIVERED", "NOT_DISPATCHED"),
            ("TOOL_EFFECT_UNKNOWN", "组件执行回执缺少明确的效果证据"),
        ),
        (
            None,
            ExecutionReply(
                "FAILED",
                "PROVIDER_REPORTED_NO_EFFECT",
                error_code="PROVIDER_UNAVAILABLE",
                error_message="off",
            ),
            ("TOOL_UNAVAILABLE", "off"),
        ),
        (
            None,
            ExecutionReply("FAILED", "PROVIDER_REPORTED_NO_EFFECT", value={"x": 1}),
            ("TOOL_UNAVAILABLE", "组件执行结果未能交付"),
        ),
    ],
)
async def test_invoke_maps_values_and_effect_errors_from_replies(approval, reply, expected) -> None:
    """回执按效果证据、交付状态和错误码映射为值或类型化错误。"""
    service, catalog, runtime, _ = _service(
        replies=[reply], approval_kind="tool_approval" if approval is not None else None
    )
    await service.register(CallerIdentity(PRINCIPAL, "dom"), _command())
    execute = catalog.registrations[0][3]

    if isinstance(expected, tuple):
        with pytest.raises(CoreError) as caught:
            await execute(_request(approval))
        assert (caught.value.code, str(caught.value)) == expected
    else:
        assert await execute(_request(approval)) == expected


@pytest.mark.asyncio
async def test_wait_timeout_is_polled_and_transport_failure_keeps_effect_uncertainty() -> None:
    """等待超时继续轮询；端口失败在无批准时不可用、有批准时效果未知。"""
    runtime = _Runtime([ExecutionReply("DELIVERED", "PROVIDER_REPORTED_EFFECT", {"ok": True})])
    runtime.wait_timeouts = 2
    service, catalog, _, _ = _service(runtime=runtime, approval_kind="tool_approval")
    await service.register(CallerIdentity(PRINCIPAL, "dom"), _command())
    execute = catalog.registrations[0][3]

    assert await execute(_request(ApprovalGrant("plan-1", 123))) == {"ok": True}
    assert runtime.wait_calls == 3
    assert runtime.closed == ["probe-1", "inv-1", "probe-2"]

    for approval, code, message in (
        (None, "TOOL_UNAVAILABLE", "组件执行端口不可用"),
        (ApprovalGrant("plan-1", 123), "TOOL_EFFECT_UNKNOWN", "无法确认组件执行效果"),
    ):
        failing_runtime = _Runtime()
        failing_runtime.wait_error = ExecutorPortError("transport down")
        failing_service, failing_catalog, _, _ = _service(
            runtime=failing_runtime, approval_kind="tool_approval" if approval else None
        )
        await failing_service.register(CallerIdentity(PRINCIPAL, "dom"), _command())
        with pytest.raises(CoreError) as caught:
            await failing_catalog.registrations[0][3](_request(approval))
        assert (caught.value.code, str(caught.value)) == (code, message)
        assert failing_runtime.closed == ["probe-1", "inv-1", "probe-2"]


@pytest.mark.asyncio
async def test_cancelled_execution_cancels_and_closes_invocation_then_handle() -> None:
    """执行等待被取消时，向运行时取消调用并关闭调用与端口句柄。"""
    runtime = _Runtime()
    runtime.block = asyncio.Event()
    service, catalog, _, _ = _service(runtime=runtime)
    await service.register(CallerIdentity(PRINCIPAL, "dom"), _command())
    execute = catalog.registrations[0][3]

    task = asyncio.create_task(execute(_request()))
    await runtime.wait_started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert runtime.cancelled == ["inv-1"]
    assert runtime.closed == ["probe-1", "inv-1", "probe-2"]


@pytest.mark.parametrize("evidence", ["NOT_DISPATCHED", "PROVIDER_REPORTED_EFFECT", "UNKNOWN"])
async def test_plan_requires_explicit_no_effect(evidence):
    """成功的计划必须有提供方的无效果证据。"""
    service, catalog, runtime, _ = _service(
        replies=[ExecutionReply("DELIVERED", evidence, {"plan_id": "p"})], approval_kind="hitl"
    )
    await service.register(CallerIdentity(PRINCIPAL, "dom"), _command())
    plan = catalog.registrations[0][4]
    with pytest.raises(CoreError) as caught:
        await plan(PlanRequest(REF, _address(), {}))
    assert caught.value.code == "TOOL_EFFECT_UNKNOWN" and caught.value.effect_unknown
    assert runtime.closed == ["probe-1", "inv-1", "probe-2"]


@pytest.mark.parametrize("effectful", [False, True])
async def test_catalog_effect_policy_is_independent_of_approval(effectful):
    """即使凭证与副作用看起来相反，也必须采用目录结论。"""
    service, catalog, runtime, _ = _service()
    catalog.effectful = lambda ref: effectful
    runtime.wait_error = ExecutorPortError("disconnected")
    await service.register(CallerIdentity(PRINCIPAL, "dom"), _command())
    execute = catalog.registrations[0][3]
    with pytest.raises(CoreError) as caught:
        await execute(_request(None if effectful else ApprovalGrant("approved", 123)))
    assert caught.value.code == ("TOOL_EFFECT_UNKNOWN" if effectful else "TOOL_UNAVAILABLE")
    assert len(runtime.invokes) == 1


async def test_cancel_during_submission_recovers_invocation_from_error():
    """取消与丢失提交确认相遇时，回收原调用，不重新派发。"""
    service, catalog, runtime, _ = _service()
    await service.register(CallerIdentity(PRINCIPAL, "dom"), _command())
    entered, release = asyncio.Event(), asyncio.Event()

    async def submit(*args):
        entered.set()
        await release.wait()
        raise ExecutorRequestError("SUBMISSION_UNKNOWN", "submitted")

    runtime.invoke = submit
    task = asyncio.create_task(catalog.registrations[0][3](_request()))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runtime.cancelled == ["submitted"] and runtime.wait_calls == 0
    assert runtime.closed == ["probe-1", "submitted", "probe-2"]


async def test_cancel_open_closes_the_late_handle():
    """端口在取消后才打开时也须关闭，不写入登记。"""
    service, catalog, runtime, _ = _service()
    entered, release = asyncio.Event(), asyncio.Event()

    async def opening(*args):
        entered.set()
        await release.wait()
        return OpenedHandle("late", "dom", CONTRACT)

    runtime.open = opening
    task = asyncio.create_task(service.register(CallerIdentity(PRINCIPAL, "dom"), _command()))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runtime.closed == ["late"] and not catalog.registrations
