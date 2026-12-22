"""核验执行链管理服务的控制范围、分支命令投影、压缩通知与成员委派。"""

import pytest
from ghrah.entity.common import ActionOutcome
from ghrah.legacy.agents.service.action_chain import init_id
from ghrah.legacy.communication.records import (
    DeliveryRecord,
    DeliveryState,
    MessageKind,
    MessageRecord,
    RoomAddress,
    TurnRecord,
)
from ghrah.legacy.errors import CoreError
from ghrah.service.agents import AgentManagerService

AGENT_ID = "agent-1"
BRANCH_ID = "branch-1"
OTHER_BRANCH = "branch-2"
TURN_ID = "turn-1"
DELIVERY_ID = "delivery-1"
REQUEST_ID = "request-1"
PROJECT_ID = "project-1"
ROOM_ID = "room-1"


def make_turn(
    *,
    branch_id: str = BRANCH_ID,
    project_id: str = PROJECT_ID,
    room_id: str = ROOM_ID,
    turn_id: str = TURN_ID,
) -> TurnRecord:
    """构造带指定分支和 Room 归属的持久轮次。"""
    room = RoomAddress(project_id, room_id)
    message = MessageRecord(
        "message-1", "user-1", False, REQUEST_ID, "执行", MessageKind.REQUEST, room=room
    )
    delivery = DeliveryRecord(
        7,
        DELIVERY_ID,
        AGENT_ID,
        branch_id,
        DeliveryState.PROCESSING,
        "instance-1",
        None,
        "2026-01-01T00:00:00Z",
        "2026-01-01T00:00:01Z",
        "2026-01-01T00:00:02Z",
        2,
        pause_mode="soft",
    )
    reply = MessageRecord("reply-1", AGENT_ID, True, None, "完成", MessageKind.RESPONSE, room=room)
    return TurnRecord(turn_id, message, delivery, reply)


class FakeQueries:
    """记录读面委派并返回固定中性信封。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.outcomes: dict[str, ActionOutcome] = {}

    def _answer(self, name: str, **kwargs) -> ActionOutcome:
        self.calls.append((name, kwargs))
        return self.outcomes.get(name, ActionOutcome({"query": name}))

    def branches(self, **kwargs) -> ActionOutcome:
        return self._answer("branches", **kwargs)

    def history(self, **kwargs) -> ActionOutcome:
        return self._answer("history", **kwargs)

    def topology(self, **kwargs) -> ActionOutcome:
        return self._answer("topology", **kwargs)

    def turn(self, **kwargs) -> ActionOutcome:
        return self._answer("turn", **kwargs)

    def node(self, **kwargs) -> ActionOutcome:
        return self._answer("node", **kwargs)

    def default_branch(self, **kwargs) -> ActionOutcome:
        return self._answer("default_branch", **kwargs)

    def configuration(self, **kwargs) -> ActionOutcome:
        return self._answer("configuration", **kwargs)


class FakeCommands:
    """记录命令端口调用并返回可配置的命令结果。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.active: TurnRecord | None = None
        self.turn_value = make_turn()
        self.control_result: tuple[TurnRecord, bool] = (make_turn(), True)
        self.create_result: tuple[dict, bool] = (
            {"branch_id": "new-branch", "agent_id": AGENT_ID, "name": "新分支"},
            True,
        )
        self.fork_result: tuple[dict, bool] = (
            {"branch_id": "forked", "agent_id": AGENT_ID, "name": "派生"},
            True,
        )
        self.update_result: tuple[dict, bool] = (
            {"branch_id": BRANCH_ID, "agent_id": AGENT_ID, "name": "改名"},
            True,
        )
        self.configure_result: tuple[dict, bool] = ({"head_node_id": "head-2"}, True)
        self.compaction_result: tuple[dict, bool] = ({"state": "pending"}, True)
        self.status_value: dict = {"state": "ready", "summary": None}
        self.notified: list[str] = []

    def require_branch(self, agent_id: str, branch_id: str) -> None:
        self.calls.append(("require_branch", agent_id, branch_id))

    def active_control_turn(self, agent_id: str, branch_id: str) -> TurnRecord | None:
        self.calls.append(("active_control_turn", agent_id, branch_id))
        return self.active

    def turn(self, agent_id: str, turn_id: str) -> TurnRecord:
        self.calls.append(("turn", agent_id, turn_id))
        return self.turn_value

    def request_control(self, agent_id: str, **kwargs) -> tuple[TurnRecord, bool]:
        self.calls.append(("request_control", agent_id, kwargs))
        return self.control_result

    def create_branch(self, agent_id: str, **kwargs) -> tuple[dict, bool]:
        self.calls.append(("create_branch", agent_id, kwargs))
        return self.create_result

    def fork(self, agent_id: str, **kwargs) -> tuple[dict, bool]:
        self.calls.append(("fork", agent_id, kwargs))
        return self.fork_result

    def update_branch(self, agent_id: str, **kwargs) -> tuple[dict, bool]:
        self.calls.append(("update_branch", agent_id, kwargs))
        return self.update_result

    def configure(self, agent_id: str, **kwargs) -> tuple[dict, bool]:
        self.calls.append(("configure", agent_id, kwargs))
        return self.configure_result

    def submit_compaction(self, agent_id: str, **kwargs) -> tuple[dict, bool]:
        self.calls.append(("submit_compaction", agent_id, kwargs))
        return self.compaction_result

    def compaction_status(self, agent_id: str, **kwargs) -> dict:
        self.calls.append(("compaction_status", agent_id, kwargs))
        return self.status_value

    def notify(self, agent_id: str) -> None:
        self.notified.append(agent_id)


class FakeAbilities:
    """记录能力成员端口调用并返回固定中性信封。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.list_outcome = ActionOutcome({"items": [], "next_cursor": None})
        self.update_outcome = ActionOutcome({"changed": True}, "EFFECT_OCCURRED")

    def list_members(self, agent_id: str) -> ActionOutcome:
        self.calls.append(("list_members", agent_id))
        return self.list_outcome

    def update_members(self, agent_id: str, members: list) -> ActionOutcome:
        self.calls.append(("update_members", agent_id, members))
        return self.update_outcome


def build() -> tuple[AgentManagerService, FakeQueries, FakeCommands, FakeAbilities]:
    """装配使用内存端口的执行链管理服务。"""
    queries, commands, abilities = FakeQueries(), FakeCommands(), FakeAbilities()
    service = AgentManagerService(queries=queries, commands=commands, abilities=abilities)
    return service, queries, commands, abilities


def test_pause_without_target_reads_active_turn_and_keeps_scope() -> None:
    """默认暂停只探测当前活动轮次，并按 Project/Room 作用域决定是否可见。"""
    service, _queries, commands, _abilities = build()
    commands.active = make_turn()

    matched = service.control_turn(
        "pause",
        agent_id=AGENT_ID,
        project_id=PROJECT_ID,
        room_id=ROOM_ID,
        branch_id=BRANCH_ID,
    )
    assert matched.effect == "NO_EFFECT"
    assert matched.value["changed"] is False
    assert matched.value["turn_id"] == TURN_ID
    assert commands.calls == [
        ("require_branch", AGENT_ID, BRANCH_ID),
        ("active_control_turn", AGENT_ID, BRANCH_ID),
    ]

    commands.calls.clear()
    other_room = service.control_turn(
        "pause",
        agent_id=AGENT_ID,
        project_id=PROJECT_ID,
        room_id="room-2",
        branch_id=BRANCH_ID,
    )
    assert other_room.value == {"state": "idle", "changed": False}
    assert other_room.effect == "NO_EFFECT"

    commands.active = None
    idle = service.control_turn("pause", agent_id=AGENT_ID, branch_id=BRANCH_ID)
    assert idle.value == {"state": "idle", "changed": False}
    assert idle.effect == "NO_EFFECT"


def test_control_requires_precise_identifiers_and_first_reads_branch() -> None:
    """带目标的控制必须有轮次、投递和请求标识，且先核对分支归属。"""
    service, _queries, commands, _abilities = build()
    with pytest.raises(CoreError, match="轮次控制需要准确的轮次、投递和请求标识") as error:
        service.control_turn("resume", agent_id=AGENT_ID, branch_id=BRANCH_ID)
    assert error.value.code == "INVALID_ARGUMENT"
    assert commands.calls == [("require_branch", AGENT_ID, BRANCH_ID)]

    commands.calls.clear()
    with pytest.raises(CoreError, match="轮次暂停模式无效"):
        service.control_turn(
            "pause",
            agent_id=AGENT_ID,
            branch_id=BRANCH_ID,
            turn_id=TURN_ID,
            delivery_id=DELIVERY_ID,
            request_id=REQUEST_ID,
        )
    assert commands.calls == [("require_branch", AGENT_ID, BRANCH_ID)]


@pytest.mark.parametrize(
    ("action", "mode"),
    [("pause", "soft"), ("pause", "hard"), ("resume", None), ("abort", None)],
)
def test_control_dispatches_exact_operation_and_wraps_changed(
    action: str, mode: str | None
) -> None:
    """核验控制命令的精确目标、模式映射与变更结果信封。"""
    service, _queries, commands, _abilities = build()
    result = service.control_turn(
        action,
        agent_id=AGENT_ID,
        project_id=PROJECT_ID,
        room_id=ROOM_ID,
        branch_id=BRANCH_ID,
        turn_id=TURN_ID,
        delivery_id=DELIVERY_ID,
        instance_id="instance-1",
        generation=3,
        request_id=REQUEST_ID,
        mode=mode,
    )
    assert result.effect == "EFFECT_OCCURRED"
    assert result.value["changed"] is True
    assert result.value["turn_id"] == TURN_ID
    assert commands.calls == [
        ("require_branch", AGENT_ID, BRANCH_ID),
        ("turn", AGENT_ID, TURN_ID),
        (
            "request_control",
            AGENT_ID,
            {
                "branch_id": BRANCH_ID,
                "turn_id": TURN_ID,
                "delivery_id": DELIVERY_ID,
                "generation": 3,
                "request_id": REQUEST_ID,
                "instance_id": "instance-1",
                "operation": mode if action == "pause" else action,
            },
        ),
    ]


def test_control_rejects_unknown_turn_scope_and_invalid_mode() -> None:
    """轮次不属于所选分支或作用域时统一报告 TURN_NOT_FOUND。"""
    service, _queries, commands, _abilities = build()
    commands.turn_value = make_turn(branch_id=OTHER_BRANCH)
    with pytest.raises(CoreError, match="轮次不属于指定的 Project、Room 和分支") as error:
        service.control_turn(
            "pause",
            agent_id=AGENT_ID,
            branch_id=BRANCH_ID,
            turn_id=TURN_ID,
            delivery_id=DELIVERY_ID,
            request_id=REQUEST_ID,
            mode="soft",
        )
    assert error.value.code == "TURN_NOT_FOUND"

    commands.turn_value = make_turn()
    with pytest.raises(CoreError, match="轮次不属于指定的 Project、Room 和分支"):
        service.control_turn(
            "resume",
            agent_id=AGENT_ID,
            project_id=PROJECT_ID,
            room_id="room-2",
            branch_id=BRANCH_ID,
            turn_id=TURN_ID,
            delivery_id=DELIVERY_ID,
            request_id=REQUEST_ID,
        )

    with pytest.raises(CoreError, match="轮次暂停模式无效"):
        service.control_turn(
            "pause",
            agent_id=AGENT_ID,
            branch_id=BRANCH_ID,
            turn_id=TURN_ID,
            delivery_id=DELIVERY_ID,
            request_id=REQUEST_ID,
            mode="resume",
        )

    with pytest.raises(CoreError, match="轮次暂停模式无效"):
        service.control_turn(
            "resume",
            agent_id=AGENT_ID,
            branch_id=BRANCH_ID,
            turn_id=TURN_ID,
            delivery_id=DELIVERY_ID,
            request_id=REQUEST_ID,
            mode="soft",
        )


def test_fork_from_init_creates_branch_and_pins_logical_start() -> None:
    """从逻辑起点派生时调用创建分支，并补上固定逻辑根标识。"""
    service, _queries, commands, _abilities = build()
    result = service.fork(
        agent_id=AGENT_ID,
        branch_id=BRANCH_ID,
        node_id=init_id(AGENT_ID),
        name="新分支",
        request_id=REQUEST_ID,
    )
    assert result.value == {
        "branch_id": "new-branch",
        "name": "新分支",
        "init_node_id": init_id(AGENT_ID),
        "changed": True,
    }
    assert result.effect == "EFFECT_OCCURRED"
    assert commands.calls == [
        ("require_branch", AGENT_ID, BRANCH_ID),
        ("create_branch", AGENT_ID, {"name": "新分支", "request_id": REQUEST_ID}),
    ]


def test_fork_from_node_passes_terminal_mode_and_projects_branch() -> None:
    """从真实节点派生时透传终态模式，并去除 Agent 归属后附加变更标记。"""
    service, _queries, commands, _abilities = build()
    commands.fork_result = (
        {"branch_id": "forked", "agent_id": AGENT_ID, "name": "派生"},
        False,
    )
    result = service.fork(
        agent_id=AGENT_ID,
        branch_id=BRANCH_ID,
        node_id="node-1",
        name="派生",
        request_id=REQUEST_ID,
        terminal_only=True,
    )
    assert result.value == {"branch_id": "forked", "name": "派生", "changed": False}
    assert result.effect == "NO_EFFECT"
    assert commands.calls[-1] == (
        "fork",
        AGENT_ID,
        {
            "branch_id": BRANCH_ID,
            "node_id": "node-1",
            "name": "派生",
            "request_id": REQUEST_ID,
            "terminal_only": True,
        },
    )


def test_fork_rejects_non_bool_mode_and_terminal_only_from_init() -> None:
    """派生模式只接受布尔值，逻辑起点不能作为终态轮次结尾派生。"""
    service, _queries, commands, _abilities = build()
    with pytest.raises(CoreError, match="派生模式无效") as error:
        service.fork(
            agent_id=AGENT_ID,
            branch_id=BRANCH_ID,
            node_id="node-1",
            name="派生",
            request_id=REQUEST_ID,
            terminal_only=1,
        )
    assert error.value.code == "INVALID_ARGUMENT"
    assert commands.calls == []

    with pytest.raises(CoreError, match="逻辑起点不是已结算轮次的结尾"):
        service.fork(
            agent_id=AGENT_ID,
            branch_id=BRANCH_ID,
            node_id=init_id(AGENT_ID),
            name="派生",
            request_id=REQUEST_ID,
            terminal_only=True,
        )
    assert commands.calls == [("require_branch", AGENT_ID, BRANCH_ID)]


def test_update_branch_validates_archive_and_projects_changed() -> None:
    """归档标志必须为布尔值，更新结果去除 Agent 归属并带 changed。"""
    service, _queries, commands, _abilities = build()
    with pytest.raises(CoreError, match="分支更新模式无效"):
        service.update_branch(agent_id=AGENT_ID, branch_id=BRANCH_ID, archive="yes")
    assert commands.calls == []

    commands.update_result = (
        {"branch_id": BRANCH_ID, "agent_id": AGENT_ID, "archived": True},
        True,
    )
    result = service.update_branch(
        agent_id=AGENT_ID,
        branch_id=BRANCH_ID,
        expected_name="main",
        archive=True,
    )
    assert result.value == {"branch_id": BRANCH_ID, "archived": True, "changed": True}
    assert result.effect == "EFFECT_OCCURRED"
    assert commands.calls == [
        ("require_branch", AGENT_ID, BRANCH_ID),
        (
            "update_branch",
            AGENT_ID,
            {"branch_id": BRANCH_ID, "name": None, "expected_name": "main", "archive": True},
        ),
    ]


def test_configure_requires_branch_and_projects_changed() -> None:
    """配置提交先核对分支，再把端口变化标记折叠为 Provider 可读结果。"""
    service, _queries, commands, _abilities = build()
    commands.configure_result = ({"head_node_id": "head-2"}, False)
    result = service.configure(
        agent_id=AGENT_ID,
        branch_id=BRANCH_ID,
        expected_head="head-1",
        configuration={"model_endpoint": "next"},
        request_id=REQUEST_ID,
        expected_revision="original",
        tool_selection=[{"name": "search"}],
        tool_policy_editable=False,
    )
    assert result.value == {"head_node_id": "head-2", "changed": False}
    assert result.effect == "NO_EFFECT"
    assert commands.calls == [
        ("require_branch", AGENT_ID, BRANCH_ID),
        (
            "configure",
            AGENT_ID,
            {
                "branch_id": BRANCH_ID,
                "expected_head": "head-1",
                "configuration": {"model_endpoint": "next"},
                "request_id": REQUEST_ID,
                "expected_revision": "original",
                "tool_selection": [{"name": "search"}],
                "tool_policy_editable": False,
            },
        ),
    ]


def test_compact_branch_notifies_only_when_command_changed() -> None:
    """压缩受理成功后唤醒执行器；幂等重放和状态读取都不发通知。"""
    service, _queries, commands, _abilities = build()
    changed = service.compact_branch(
        agent_id=AGENT_ID,
        branch_id=BRANCH_ID,
        expected_head="head-1",
        request_id=REQUEST_ID,
    )
    assert changed.value == {"state": "pending", "changed": True}
    assert changed.effect == "EFFECT_OCCURRED"
    assert commands.notified == [AGENT_ID]

    commands.compaction_result = ({"state": "pending"}, False)
    commands.notified.clear()
    unchanged = service.compact_branch(
        agent_id=AGENT_ID,
        branch_id=BRANCH_ID,
        expected_head="head-1",
        request_id=REQUEST_ID,
    )
    assert unchanged.value == {"state": "pending", "changed": False}
    assert unchanged.effect == "NO_EFFECT"
    assert commands.notified == []


def test_compaction_status_reads_branch_and_does_not_claim_change() -> None:
    """压缩状态查询不带 changed 字段或以写效果标记。"""
    service, _queries, commands, _abilities = build()
    result = service.branch_compaction_status(
        agent_id=AGENT_ID, branch_id=BRANCH_ID, request_id=REQUEST_ID
    )
    assert result.value == {"state": "ready", "summary": None}
    assert result.effect == "NO_EFFECT"
    assert commands.calls == [
        ("require_branch", AGENT_ID, BRANCH_ID),
        ("compaction_status", AGENT_ID, {"branch_id": BRANCH_ID, "request_id": REQUEST_ID}),
    ]


def test_abilities_validate_agent_and_delegate_member_outcomes() -> None:
    """能力成员读写委派成员端口，并保留效果信封和 changed 投影。"""
    service, _queries, _commands, abilities = build()
    with pytest.raises(CoreError):
        service.abilities(agent_id="bad id")
    with pytest.raises(CoreError):
        service.agent_ability_update_members(agent_id="bad id", members=[])
    assert abilities.calls == []

    listed = service.abilities(agent_id=AGENT_ID, cursor={"after": "x"})
    assert listed is abilities.list_outcome
    assert abilities.calls == [("list_members", AGENT_ID)]

    members = [{"ref": {"package": "ghrah.fs", "version": "0.2.0", "member": "read_file"}}]
    saved = service.agent_ability_update_members(agent_id=AGENT_ID, members=members)
    assert saved.value == {"changed": True}
    assert saved.effect == "EFFECT_OCCURRED"
    assert abilities.calls[-1] == ("update_members", AGENT_ID, members)

    abilities.update_outcome = ActionOutcome({"items": []}, "NO_EFFECT")
    unchanged = service.agent_ability_update_members(agent_id=AGENT_ID, members=members)
    assert unchanged.value == {"items": [], "changed": False}
    assert unchanged.effect == "NO_EFFECT"


def test_query_methods_delegate_with_keyword_arguments() -> None:
    """所有读面动作只转发到读面服务，不接触命令端口。"""
    service, queries, commands, _abilities = build()
    assert service.branches(agent_id=AGENT_ID, cursor="c", order="activity").value == {
        "query": "branches"
    }
    service.history(agent_id=AGENT_ID, branch_id=BRANCH_ID, before="10", limit=5)
    service.topology(agent_id=AGENT_ID, branches=[{"branch_id": BRANCH_ID}])
    service.turn(
        agent_id=AGENT_ID,
        branch_id=BRANCH_ID,
        turn_id=TURN_ID,
        project_id=PROJECT_ID,
        room_id=ROOM_ID,
        before_step="step-2",
    )
    service.node(
        agent_id=AGENT_ID,
        node_id="node-1",
        branch_id=BRANCH_ID,
        diagnostic_after=4,
    )
    service.default_branch(agent_id=AGENT_ID, branch_id=BRANCH_ID)
    service.configuration(agent_id=AGENT_ID, branch_id=BRANCH_ID)
    assert queries.calls == [
        ("branches", {"agent_id": AGENT_ID, "cursor": "c", "order": "activity"}),
        (
            "history",
            {"agent_id": AGENT_ID, "branch_id": BRANCH_ID, "before": "10", "limit": 5},
        ),
        ("topology", {"agent_id": AGENT_ID, "branches": [{"branch_id": BRANCH_ID}]}),
        (
            "turn",
            {
                "agent_id": AGENT_ID,
                "branch_id": BRANCH_ID,
                "turn_id": TURN_ID,
                "project_id": PROJECT_ID,
                "room_id": ROOM_ID,
                "before_step": "step-2",
            },
        ),
        (
            "node",
            {
                "agent_id": AGENT_ID,
                "node_id": "node-1",
                "branch_id": BRANCH_ID,
                "diagnostic_after": 4,
            },
        ),
        ("default_branch", {"agent_id": AGENT_ID, "branch_id": BRANCH_ID}),
        ("configuration", {"agent_id": AGENT_ID, "branch_id": BRANCH_ID}),
    ]
    assert commands.calls == []
