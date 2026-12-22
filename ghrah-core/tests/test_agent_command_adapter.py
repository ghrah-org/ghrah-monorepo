"""核验 Agent 命令适配器对 Core 上下文、压缩与轮次控制原语的边界转换。"""

from types import SimpleNamespace

from ghrah.adapters.agents import AgentCommandAdapter
from ghrah.legacy.communication.records import BranchTarget, TurnControlCommand

AGENT_ID = "agent-1"
BRANCH_ID = "branch-1"
TURN_ID = "turn-1"
DELIVERY_ID = "delivery-1"
REQUEST_ID = "request-1"
HEAD_ID = "head-1"


class FakeChains:
    """记录分支读取。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def read_branch(self, agent_id: str, branch_id: str):
        self.calls.append((agent_id, branch_id))
        return SimpleNamespace(branch_id=branch_id)


class FakeControls:
    """记录直接提交给 Core 的轮次控制命令。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def request(self, agent_id: str, command: TurnControlCommand, action: str):
        self.calls.append((agent_id, command, action))
        return ("updated-turn", True)


class FakeMessages:
    """暴露控制扫描、轮次读取与直接控制通道。"""

    def __init__(self) -> None:
        self.controls = FakeControls()
        self.calls: list[tuple] = []
        self.active = SimpleNamespace(turn_id=TURN_ID)
        self.turn_value = SimpleNamespace(turn_id=TURN_ID)

    def branch_control_turn(self, target: BranchTarget):
        self.calls.append(("branch_control_turn", target))
        return self.active

    def turn(self, agent_id: str, turn_id: str):
        self.calls.append(("turn", agent_id, turn_id))
        return self.turn_value


class FakeContexts:
    """记录分支创建、派生、更新与配置命令的全部参数。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def create_branch(self, agent_id: str, name: str, request_id: str):
        self.calls.append(("create_branch", agent_id, name, request_id))
        return ({"branch_id": "created"}, True)

    def fork(
        self, agent_id: str, branch_id: str, node_id: str, name: str, request_id: str, **kwargs
    ):
        self.calls.append(("fork", agent_id, branch_id, node_id, name, request_id, kwargs))
        return ({"branch_id": "forked"}, True)

    def update_branch(self, agent_id: str, branch_id: str, **kwargs):
        self.calls.append(("update_branch", agent_id, branch_id, kwargs))
        return ({"branch_id": branch_id}, True)

    def configure(
        self,
        agent_id: str,
        branch_id: str,
        expected_head: str,
        configuration: dict,
        request_id: str,
        **kwargs,
    ):
        self.calls.append(
            ("configure", agent_id, branch_id, expected_head, configuration, request_id, kwargs)
        )
        return ({"head_node_id": "head-2"}, True)


class FakeCompactions:
    """记录分支压缩请求受理与状态查询。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.submit_result: tuple[dict, bool] = ({"state": "pending"}, True)

    def submit(self, agent_id: str, branch_id: str, expected_head: str, request_id: str):
        self.calls.append(("submit", agent_id, branch_id, expected_head, request_id))
        return self.submit_result

    def status(self, agent_id: str, branch_id: str, request_id: str | None):
        self.calls.append(("status", agent_id, branch_id, request_id))
        return {"state": "ready"}


class FakeCore:
    """只暴露命令适配器需要的 Core 写入与读取原语。"""

    def __init__(self) -> None:
        self.action_chains = FakeChains()
        self.messages = FakeMessages()
        self.contexts = FakeContexts()
        self.branch_compactions = FakeCompactions()


class FakeExecution:
    """记录调度器的精确控制和唤醒通知。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def control(self, agent_id: str, command: TurnControlCommand, action: str):
        self.calls.append(("control", agent_id, command, action))
        return ("scheduled-turn", True)

    def notify(self, agent_id: str) -> None:
        self.calls.append(("notify", agent_id))


def test_adapter_reads_branch_active_turn_and_turn_scope() -> None:
    """分支归属、活动控制轮次与持久轮次都直接转调 Core 原语。"""
    core = FakeCore()
    adapter = AgentCommandAdapter(core, None)

    adapter.require_branch(AGENT_ID, BRANCH_ID)
    active = adapter.active_control_turn(AGENT_ID, BRANCH_ID)
    turn = adapter.turn(AGENT_ID, TURN_ID)

    assert core.action_chains.calls == [(AGENT_ID, BRANCH_ID)]
    assert core.messages.calls == [
        ("branch_control_turn", BranchTarget(AGENT_ID, BRANCH_ID)),
        ("turn", AGENT_ID, TURN_ID),
    ]
    assert active is core.messages.active
    assert turn is core.messages.turn_value


def test_adapter_control_builds_exact_command_for_core_or_scheduler() -> None:
    """无执行器时走 Core 控制通道，有执行器时走调度器，并构造同一精确命令。"""
    core = FakeCore()
    command_fields = {
        "agent_id": AGENT_ID,
        "branch_id": BRANCH_ID,
        "turn_id": TURN_ID,
        "delivery_id": DELIVERY_ID,
        "generation": 4,
        "request_id": REQUEST_ID,
        "instance_id": "instance-2",
        "operation": "soft",
    }
    expected = TurnControlCommand(BRANCH_ID, TURN_ID, DELIVERY_ID, 4, REQUEST_ID, "instance-2")

    direct = AgentCommandAdapter(core, None)
    assert direct.request_control(**command_fields) == ("updated-turn", True)
    assert core.messages.controls.calls == [(AGENT_ID, expected, "soft")]

    execution = FakeExecution()
    scheduled = AgentCommandAdapter(core, execution)
    assert scheduled.request_control(**command_fields) == ("scheduled-turn", True)
    assert execution.calls == [("control", AGENT_ID, expected, "soft")]
    assert len(core.messages.controls.calls) == 1


def test_adapter_forwards_branch_commands_and_checked_mode() -> None:
    """创建、派生、更新与配置命令原样透传，派生仅在终态模式下跳过检查。"""
    core = FakeCore()
    adapter = AgentCommandAdapter(core, None)

    assert adapter.create_branch(AGENT_ID, name="新分支", request_id=REQUEST_ID) == (
        {"branch_id": "created"},
        True,
    )
    adapter.fork(
        AGENT_ID,
        branch_id=BRANCH_ID,
        node_id="node-1",
        name="派生",
        request_id=REQUEST_ID,
        terminal_only=True,
    )
    adapter.fork(
        AGENT_ID,
        branch_id=BRANCH_ID,
        node_id="node-2",
        name="派生二",
        request_id=REQUEST_ID,
        terminal_only=False,
    )
    adapter.update_branch(
        AGENT_ID,
        branch_id=BRANCH_ID,
        name="改名",
        expected_name="原名",
        archive=False,
    )
    adapter.configure(
        AGENT_ID,
        branch_id=BRANCH_ID,
        expected_head=HEAD_ID,
        configuration={"model_endpoint": "next"},
        request_id=REQUEST_ID,
        expected_revision="previous",
        tool_selection=[{"name": "search"}],
        tool_policy_editable=False,
    )

    assert core.contexts.calls == [
        ("create_branch", AGENT_ID, "新分支", REQUEST_ID),
        (
            "fork",
            AGENT_ID,
            BRANCH_ID,
            "node-1",
            "派生",
            REQUEST_ID,
            {"terminal_only": True, "checked": False},
        ),
        (
            "fork",
            AGENT_ID,
            BRANCH_ID,
            "node-2",
            "派生二",
            REQUEST_ID,
            {"terminal_only": False, "checked": True},
        ),
        (
            "update_branch",
            AGENT_ID,
            BRANCH_ID,
            {"name": "改名", "expected_name": "原名", "archive": False},
        ),
        (
            "configure",
            AGENT_ID,
            BRANCH_ID,
            HEAD_ID,
            {"model_endpoint": "next"},
            REQUEST_ID,
            {
                "expected_revision": "previous",
                "tool_selection": [{"name": "search"}],
                "tool_policy_editable": False,
            },
        ),
    ]


def test_adapter_forwards_compaction_and_notifies_only_with_execution() -> None:
    """压缩受理与状态查询原样透传，通知仅在有执行器时调用。"""
    core = FakeCore()
    direct = AgentCommandAdapter(core, None)
    assert direct.submit_compaction(
        AGENT_ID,
        branch_id=BRANCH_ID,
        expected_head=HEAD_ID,
        request_id=REQUEST_ID,
    ) == ({"state": "pending"}, True)
    direct.notify(AGENT_ID)
    assert direct.compaction_status(AGENT_ID, branch_id=BRANCH_ID, request_id=REQUEST_ID) == {
        "state": "ready"
    }
    assert core.branch_compactions.calls == [
        ("submit", AGENT_ID, BRANCH_ID, HEAD_ID, REQUEST_ID),
        ("status", AGENT_ID, BRANCH_ID, REQUEST_ID),
    ]

    execution = FakeExecution()
    scheduled = AgentCommandAdapter(core, execution)
    core.branch_compactions.submit_result = ({"state": "pending"}, False)
    assert scheduled.submit_compaction(
        AGENT_ID,
        branch_id=BRANCH_ID,
        expected_head=HEAD_ID,
        request_id=REQUEST_ID,
    ) == ({"state": "pending"}, False)
    scheduled.notify(AGENT_ID)
    assert execution.calls == [("notify", AGENT_ID)]
