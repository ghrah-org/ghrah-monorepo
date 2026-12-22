import json
from contextlib import contextmanager

import pytest
from ghrah.legacy.agents.entity.action_chain import ActionBranch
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
from ghrah.legacy.persistence.action_chain_record import ActionNode
from ghrah.service.agents import AgentChainQueryService

AGENT_ID = "agent-1"
BRANCH_ID = "branch-1"
BRANCH_TWO = "branch-2"
TURN_ID = "turn-1"
HEAD_ID = "head-1"
PROJECT_ID = "project-1"
ROOM_ID = "room-1"


def make_branch(
    branch_id: str = BRANCH_ID,
    *,
    head: str | None = HEAD_ID,
    name: str = "main",
) -> ActionBranch:
    return ActionBranch(branch_id, AGENT_ID, name, head, False, branch_id == BRANCH_ID)


def make_node(
    sequence: int,
    node_id: str,
    kind: str = "model_replied",
    *,
    turn_id: str | None = TURN_ID,
    parent_node_id: str | None = None,
) -> ActionNode:
    return ActionNode(
        sequence,
        node_id,
        AGENT_ID,
        BRANCH_ID,
        parent_node_id,
        turn_id,
        None,
        kind,
        "2026-01-01T00:00:00Z",
        None,
        None,
        None,
        0,
        f"event-{sequence}",
    )


def make_turn() -> TurnRecord:
    room = RoomAddress(PROJECT_ID, ROOM_ID)
    message = MessageRecord(
        "message-1", "user-1", False, "request-1", "执行", MessageKind.REQUEST, room=room
    )
    delivery = DeliveryRecord(
        7,
        "delivery-1",
        AGENT_ID,
        BRANCH_ID,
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
    return TurnRecord(TURN_ID, message, delivery, reply)


class FakeReader:
    """记录查询参数并返回可定制的只读事实。"""

    def __init__(self) -> None:
        self.branches = {BRANCH_ID: make_branch()}
        self.default = self.branches[BRANCH_ID]
        self.writable = self.branches[BRANCH_ID]
        self.directory_rows: tuple = ()
        self.history_rows: tuple = ()
        self.usage = None
        self.paths: dict[str, tuple[ActionNode, ...]] = {}
        self.node_record: ActionNode | None = None
        self.reply: str | None = None
        self.failure_log = None
        self.fork = None
        self.visible_head_value = HEAD_ID
        self.turn_record = make_turn()
        self.progress = {"clipped": False, "state": "processing", "steps": [], "calls": {}}
        self.configuration_value: dict = {}
        self.calls: list[tuple] = []

    def directory(self, agent_id, *, after, limit, order):
        self.calls.append(("directory", agent_id, after, limit, order))
        return self.directory_rows

    def read_branch(self, agent_id, branch_id):
        self.calls.append(("read_branch", agent_id, branch_id))
        branch = self.branches.get(branch_id)
        if branch is None:
            raise CoreError("BRANCH_NOT_FOUND", "Agent 的 ActionChain 分支不存在")
        return branch

    def history(self, agent_id, branch_id, *, before, limit):
        self.calls.append(("history", agent_id, branch_id, before, limit))
        return self.history_rows[:limit]

    def usage_visible(self, agent_id, node_id, turn_id=None):
        self.calls.append(("usage_visible", agent_id, node_id, turn_id))
        return self.usage

    def ancestors(self, agent_id, head_node_id, limit):
        self.calls.append(("ancestors", agent_id, head_node_id, limit))
        return self.paths.get(head_node_id, ())[:limit]

    def turn_inspection(self, agent_id, branch_id, head_node_id, turn_id, room, before_step):
        self.calls.append(
            ("turn_inspection", agent_id, branch_id, head_node_id, turn_id, room, before_step)
        )
        return self.turn_record, self.progress

    def node(self, agent_id, node_id):
        self.calls.append(("node", agent_id, node_id))
        return self.node_record

    def reply_text(self, node_id):
        self.calls.append(("reply_text", node_id))
        return self.reply

    def visible_head(self, agent_id, branch_id, node_id):
        self.calls.append(("visible_head", agent_id, branch_id, node_id))
        return self.visible_head_value

    def settlement(self, node, branch_id):
        return "completed"

    def failure(self, node, branch_id, offset):
        self.calls.append(("failure", node.node_id, branch_id, offset))
        return self.failure_log

    def fork_reason(self, node, branch_id):
        self.calls.append(("fork_reason", node.node_id, branch_id))
        return self.fork

    def default_branch(self, agent_id):
        self.calls.append(("default_branch", agent_id))
        return self.default

    def require_writable(self, agent_id, branch_id):
        self.calls.append(("require_writable", agent_id, branch_id))
        return self.writable

    def configuration(self, agent_id, branch_id):
        self.calls.append(("configuration", agent_id, branch_id))
        return self.configuration_value


class FakePort:
    """记录快照开启次数，保证服务只通过一致视图读取。"""

    def __init__(self, reader: FakeReader) -> None:
        self.reader = reader
        self.opened = 0

    def configuration(self, agent_id, branch_id):
        return self.reader.configuration(agent_id, branch_id)

    @contextmanager
    def snapshot(self):
        self.opened += 1
        yield self.reader


def service_with(reader: FakeReader) -> tuple[AgentChainQueryService, FakePort]:
    port = FakePort(reader)
    service = AgentChainQueryService(port)
    reader.calls.clear()
    return service, port


def method(reader: FakeReader, name: str) -> list[tuple]:
    return [call for call in reader.calls if call[0] == name]


def test_branches_uses_bounded_directory_and_projects_cursor():
    reader = FakeReader()
    reader.directory_rows = tuple(
        (
            make_branch(f"{index:032x}", name=f"分支{index}"),
            {"activity_at": f"at-{index}", "received_at": None},
        )
        for index in range(21)
    )
    service, port = service_with(reader)

    first = service.branches(agent_id=AGENT_ID, order="id").value

    assert len(first["items"]) == 20
    assert first["next_cursor"] == f"{19:032x}"
    assert all("agent_id" not in item for item in first["items"])
    assert first["items"][0]["activity_at"] == "at-0"
    assert method(reader, "directory") == [("directory", AGENT_ID, None, 21, "id")]
    assert port.opened == 1

    reader.calls.clear()
    activity = service.branches(agent_id=AGENT_ID, cursor="cursor", order="activity").value
    last = activity["items"][-1]
    assert activity["next_cursor"] == json.dumps(
        ("activity", "at-19", last["branch_id"]), separators=(",", ":")
    )
    assert method(reader, "directory") == [("directory", AGENT_ID, "cursor", 21, "activity")]


def test_history_paginates_and_appends_logical_init_only_below_limit():
    reader = FakeReader()
    root = make_node(1, "node-1", "root")
    reader.history_rows = (
        make_node(3, "node-3", parent_node_id="node-2"),
        make_node(2, "node-2"),
        root,
    )
    reader.usage = {"input_tokens": 5}
    service, port = service_with(reader)

    final = service.history(agent_id=AGENT_ID, branch_id=BRANCH_ID, limit=5).value

    assert [item["node_id"] for item in final["items"]] == [
        "node-3",
        "node-2",
        "node-1",
        init_id(AGENT_ID),
    ]
    assert final["items"][0]["settlement"] == "completed"
    assert "settlement" not in final["items"][-1]
    assert final["items"][-2]["parent_node_id"] == init_id(AGENT_ID)
    assert final["next_cursor"] is None
    assert final["usage"] == {"input_tokens": 5}
    assert method(reader, "history") == [("history", AGENT_ID, BRANCH_ID, None, 6)]
    assert method(reader, "usage_visible") == [("usage_visible", AGENT_ID, "node-3", None)]
    assert port.opened == 1

    reader.calls.clear()
    reader.history_rows = (
        make_node(5, "node-5"),
        make_node(4, "node-4"),
        make_node(3, "node-3"),
    )
    full = service.history(agent_id=AGENT_ID, branch_id=BRANCH_ID, limit=3).value

    assert [item["node_id"] for item in full["items"]] == ["node-5", "node-4", "node-3"]
    assert full["next_cursor"] == "3"
    assert method(reader, "history") == [("history", AGENT_ID, BRANCH_ID, None, 4)]
    assert method(reader, "usage_visible") == [("usage_visible", AGENT_ID, "node-5", None)]

    reader.calls.clear()
    reader.history_rows = (make_node(2, "node-2"), make_node(1, "node-1", "root"))
    mid = service.history(agent_id=AGENT_ID, branch_id=BRANCH_ID, before="3", limit=5).value
    assert [item["node_id"] for item in mid["items"]][-1] == init_id(AGENT_ID)
    assert mid["usage"] is None
    assert method(reader, "history") == [("history", AGENT_ID, BRANCH_ID, 3, 6)]
    assert method(reader, "usage_visible") == []


def test_history_validates_branch_before_page_and_cursor():
    reader = FakeReader()
    service, _port = service_with(reader)

    with pytest.raises(CoreError, match="分支不存在"):
        service.history(agent_id=AGENT_ID, branch_id="missing", limit=0)
    assert len(method(reader, "history")) == 0

    for limit in (True, 0, 21):
        with pytest.raises(CoreError, match="分页条数无效"):
            service.history(agent_id=AGENT_ID, branch_id=BRANCH_ID, limit=limit)
    for before in ("abc", "-1", "1" * 20):
        with pytest.raises(CoreError, match="轮次历史游标无效"):
            service.history(agent_id=AGENT_ID, branch_id=BRANCH_ID, before=before)
    assert method(reader, "history") == []
    assert method(reader, "usage_visible") == []


def test_node_projects_init_and_clips_long_model_reply():
    reader = FakeReader()
    service, port = service_with(reader)

    root = service.node(agent_id=AGENT_ID, node_id=init_id(AGENT_ID), branch_id=BRANCH_ID).value
    assert root["kind"] == "init" and root["fork_reason"] is None
    assert root["node_id"] == init_id(AGENT_ID)
    assert method(reader, "node") == []
    assert method(reader, "read_branch") == [("read_branch", AGENT_ID, BRANCH_ID)]

    reader.calls.clear()
    reader.node_record = make_node(5, "node-5", parent_node_id="head-1")
    reader.reply = "字" * 6000
    reader.failure_log = {"text": "失败", "next_offset": None}
    reader.fork = "派生"
    reader.usage = {"input_tokens": 9}
    reader.visible_head_value = HEAD_ID
    value = service.node(
        agent_id=AGENT_ID,
        node_id="node-5",
        branch_id=BRANCH_ID,
        diagnostic_after=12,
    ).value

    assert value["model_text"] == "字" * 2048 + "\n…（较长回复已截取）"
    assert value["sequence"] == "5"
    assert "agent_id" not in value
    assert value["settlement"] == "completed"
    assert value["failure_log"] == {"text": "失败", "next_offset": None}
    assert value["fork_reason"] == "派生"
    assert value["turn_usage"] == {"input_tokens": 9}
    assert method(reader, "failure") == [("failure", "node-5", BRANCH_ID, 12)]
    assert method(reader, "usage_visible") == [("usage_visible", AGENT_ID, HEAD_ID, TURN_ID)]
    assert port.opened == 2

    reader.calls.clear()
    reader.node_record = make_node(6, "node-6", turn_id=None)
    reader.reply = "短回复"
    reader.failure_log = None
    reader.fork = None
    short = service.node(agent_id=AGENT_ID, node_id="node-6", branch_id=BRANCH_ID).value
    assert short["model_text"] == "短回复"
    assert short["turn_usage"] is None
    assert method(reader, "usage_visible") == []

    reader.calls.clear()
    reader.node_record = make_node(7, "node-7", kind="tool_returned")
    reader.reply = "不读取"
    tool = service.node(agent_id=AGENT_ID, node_id="node-7", branch_id=BRANCH_ID).value
    assert "model_text" not in tool
    assert method(reader, "reply_text") == []


def test_turn_clipping_hides_inherited_result_and_validates_scope():
    reader = FakeReader()
    reader.turn_record = make_turn()
    reader.progress = {
        "clipped": True,
        "state": "clipped",
        "steps": [{"node_id": "step-1"}],
        "calls": {"completed": 1, "running": 0, "pending": 0},
    }
    reader.usage = {"input_tokens": 11}
    service, port = service_with(reader)

    value = service.turn(
        agent_id=AGENT_ID,
        branch_id=BRANCH_ID,
        turn_id=TURN_ID,
        project_id=PROJECT_ID,
        room_id=ROOM_ID,
    ).value

    assert value["clipped"] is True and value["state"] == "clipped"
    assert value["reply"] is None
    assert value["finished_at"] is None and value["error"] is None
    assert value["instance_id"] is None and value["delivery_id"] is None
    assert value["generation"] == 0 and value["pause_mode"] is None
    assert value["steps"] == [{"node_id": "step-1"}]
    assert value["branch_id"] == BRANCH_ID and value["head_node_id"] == HEAD_ID
    assert value["sender_id"] == "user-1" and value["sender_is_agent"] is False
    assert value["usage"] == {"input_tokens": 11}
    assert method(reader, "turn_inspection") == [
        (
            "turn_inspection",
            AGENT_ID,
            BRANCH_ID,
            HEAD_ID,
            TURN_ID,
            RoomAddress(PROJECT_ID, ROOM_ID),
            None,
        )
    ]
    assert port.opened == 1

    reader.progress = {"clipped": False, "state": "processing", "steps": [], "calls": {}}
    reader.calls.clear()
    live = service.turn(agent_id=AGENT_ID, branch_id=BRANCH_ID, turn_id=TURN_ID).value
    assert live["clipped"] is False and live["state"] == "processing"
    assert live["reply"] == {"message_id": "reply-1", "text": "完成"}
    assert live["delivery_id"] == "delivery-1" and live["generation"] == 2
    assert live["pause_mode"] == "soft"
    assert live["finished_at"] == "2026-01-01T00:00:02Z"

    reader.calls.clear()
    with pytest.raises(CoreError, match="Room 消息需要项目标识"):
        service.turn(agent_id=AGENT_ID, branch_id=BRANCH_ID, turn_id=TURN_ID, room_id=ROOM_ID)
    assert method(reader, "turn_inspection") == []


def test_default_branch_configuration_and_unknown_branch():
    reader = FakeReader()
    service, port = service_with(reader)

    default = service.default_branch(agent_id=AGENT_ID).value
    assert default["branch_id"] == BRANCH_ID
    assert default["init_node_id"] == init_id(AGENT_ID)
    assert "agent_id" not in default
    assert method(reader, "default_branch") == [("default_branch", AGENT_ID)]
    assert method(reader, "require_writable") == [("require_writable", AGENT_ID, BRANCH_ID)]

    reader.writable = make_branch(head=None)
    with pytest.raises(CoreError, match="尚无链头"):
        service.default_branch(agent_id=AGENT_ID, branch_id=BRANCH_ID)

    reader.configuration_value = {"model": "catalog/model"}
    assert service.configuration(agent_id=AGENT_ID, branch_id=BRANCH_ID).value == {
        "model": "catalog/model"
    }
    assert method(reader, "configuration") == [("configuration", AGENT_ID, BRANCH_ID)]

    with pytest.raises(CoreError, match="分支不存在"):
        service.configuration(agent_id=AGENT_ID, branch_id="missing")
    assert port.opened == 4


def test_topology_connects_real_paths_and_rejects_bad_addresses():
    reader = FakeReader()
    n1 = make_node(1, "node-1", "root")
    n2 = make_node(2, "node-2", parent_node_id="node-1")
    n3 = make_node(3, "node-3", parent_node_id="node-2")
    n4 = make_node(4, "node-4", parent_node_id="node-3")
    n5 = make_node(5, "node-5", parent_node_id="node-2")
    reader.paths = {
        "node-4": (n4, n3, n2, n1),
        "node-5": (n5, n2, n1),
    }
    reader.branches = {
        BRANCH_ID: make_branch(BRANCH_ID, head="node-4"),
        BRANCH_TWO: make_branch(BRANCH_TWO, head="node-5", name="fork"),
    }
    service, port = service_with(reader)

    value = service.topology(
        agent_id=AGENT_ID,
        branches=[{"branch_id": BRANCH_ID}, {"branch_id": BRANCH_TWO}],
    ).value

    assert value["fork_node_ids"] == ["node-2"]
    assert [lane["head_node_id"] for lane in value["lanes"]] == ["node-4", "node-5"]
    assert value["lanes"][0]["path"][-1] == {
        "node_id": init_id(AGENT_ID),
        "omitted": 0,
    }
    assert all(not lane["truncated"] for lane in value["lanes"])
    assert sum(node["kind"] == "init" for node in value["nodes"]) == 1
    root = next(node for node in value["nodes"] if node["node_id"] == "node-1")
    assert root["parent_node_id"] == init_id(AGENT_ID)
    assert all("agent_id" not in node for node in value["nodes"])
    assert port.opened == 1
    assert method(reader, "ancestors") == [
        ("ancestors", AGENT_ID, "node-4", 192),
        ("ancestors", AGENT_ID, "node-5", 192),
    ]

    reader.calls.clear()
    for branches in ([], [{"branch_id": BRANCH_ID}] * 7):
        with pytest.raises(CoreError, match="请选择一至六条分支"):
            service.topology(agent_id=AGENT_ID, branches=branches)
    assert port.opened == 1

    with pytest.raises(CoreError, match="分支轨迹地址无效"):
        service.topology(agent_id=AGENT_ID, branches=[{"branch_id": BRANCH_ID, "extra": 1}])
    with pytest.raises(CoreError, match="分支轨迹地址重复"):
        service.topology(
            agent_id=AGENT_ID,
            branches=[{"branch_id": BRANCH_ID}, {"branch_id": BRANCH_ID}],
        )
    with pytest.raises(CoreError, match="分支不存在"):
        service.topology(agent_id=AGENT_ID, branches=[{"branch_id": "missing"}])
