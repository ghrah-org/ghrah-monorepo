"""Room 消息应用服务的单元测试：受理、分页、详情、归档与人工响应。"""

import json
from base64 import b64decode
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from ghrah.entity.messages import (
    ROOM_INPUT_ASK,
    ROOM_INPUT_WORKSPACE_SHELL,
    ROOM_INPUT_WORKSPACE_WRITE,
)
from ghrah.legacy.agents.service.ask import ASK_KIND, ask_answers
from ghrah.legacy.agents.service.tool_approval import approval_answer
from ghrah.legacy.communication.records import (
    BranchTarget,
    DeliveryRecord,
    DeliveryState,
    DeliveryView,
    MessageBatchReceipt,
    MessageKind,
    MessageRecord,
    RoomAddress,
    TurnRecord,
)
from ghrah.legacy.errors import CoreError
from ghrah.service.messages.room_views import encode_room_payload, turn_detail_wire
from ghrah.service.messages.rooms import DETAIL_BYTES, SENDER, RoomService

AGENT_ID = "agent-1"
BRANCH_ID = "branch-1"
TURN_ID = "turn-1"
HEAD_ID = "head-1"
PROJECT_ID = "project-1"
ROOM_ID = "room-1"


def make_turn(
    turn_id: str = TURN_ID,
    sequence: int = 7,
    *,
    room_id: str = ROOM_ID,
    text: str = "执行",
    reply_text: str | None = "完成",
) -> TurnRecord:
    """构造一轮带 Room 地址、投递与可选回复的持久记录。"""
    room = RoomAddress(PROJECT_ID, room_id)
    message = MessageRecord(
        f"message-{sequence}",
        "user-1",
        False,
        "request-1",
        text,
        MessageKind.REQUEST,
        room=room,
    )
    delivery = DeliveryRecord(
        sequence,
        f"delivery-{sequence}",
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
        position=0,
    )
    reply = (
        MessageRecord(
            f"reply-{sequence}",
            AGENT_ID,
            True,
            None,
            reply_text,
            MessageKind.RESPONSE,
            room=room,
        )
        if reply_text is not None
        else None
    )
    return TurnRecord(turn_id, message, delivery, reply)


class FakeRoomRuntime:
    """实现 RoomRuntime 端口并记录所有调用参数。"""

    def __init__(self) -> None:
        turn = make_turn()
        self.receipt = MessageBatchReceipt(turn.message, (turn,), True)
        self.branch = SimpleNamespace(branch_id=BRANCH_ID, head_node_id=HEAD_ID)
        self.through = 0
        self.page: tuple[TurnRecord, ...] = ()
        self.turn_record = make_turn()
        self.tools: dict = {}
        self.inputs: dict[str, dict] = {}
        self.archive_changed = True
        self.respond_result: tuple[dict, bool] = ({"accepted": True}, True)
        self.calls: list[tuple] = []

    def accept_external(self, sender, targets, submission, *, room, allow_new):
        self.calls.append(("accept_external", sender, targets, submission, room, allow_new))
        return self.receipt

    def read_branch(self, agent_id, branch_id):
        self.calls.append(("read_branch", agent_id, branch_id))
        return self.branch

    def require_writable(self, agent_id, branch_id):
        self.calls.append(("require_writable", agent_id, branch_id))
        return self.branch

    def archive_through(self, room):
        self.calls.append(("archive_through", room))
        return self.through

    def turns(self, room, *, before, after, limit):
        self.calls.append(("turns", room, before, after, limit))
        return self.page

    def delivery(self, agent_id, delivery_id):
        self.calls.append(("delivery", agent_id, delivery_id))
        return self.delivery_record

    def turn(self, agent_id, turn_id):
        self.calls.append(("turn", agent_id, turn_id))
        return self.turn_record

    def tool_statuses(self, room, turn_ids):
        self.calls.append(("tool_statuses", room, turn_ids))
        return self.tools

    def pending_inputs(self, room, turn_ids, *, kind):
        self.calls.append(("pending_inputs", room, turn_ids, kind))
        return self.inputs.get(kind, {})

    def archive_history(self, room):
        self.calls.append(("archive_history", room))
        return self.archive_changed

    def respond(self, room, agent_id, request_id, answers, *, kind, normalize):
        self.calls.append(("respond", room, agent_id, request_id, answers, kind, normalize))
        return self.respond_result


@pytest.mark.parametrize(
    ("created", "effect"),
    [(True, "EFFECT_OCCURRED"), (False, "NO_EFFECT")],
)
def test_append_returns_receipt_and_target_branch_head(created, effect) -> None:
    """外部文本受理保留幂等效果，并在回执后读回收件分支链头。"""
    runtime = FakeRoomRuntime()
    turn = make_turn()
    runtime.receipt = MessageBatchReceipt(turn.message, (turn,), created)
    service = RoomService(runtime)

    outcome = service.append(
        project_id=PROJECT_ID,
        room_id=ROOM_ID,
        agent_id=AGENT_ID,
        client_request_id="request-1",
        allow_new=True,
        branch_id=BRANCH_ID,
        text="执行",
        blocks=None,
    )

    assert outcome.effect == effect
    assert outcome.value["created"] is created
    assert outcome.value["message_id"] == "message-7"
    assert outcome.value["branch_head"] == {
        "branch_id": BRANCH_ID,
        "head_node_id": HEAD_ID,
    }
    accept = runtime.calls[0]
    assert accept[0:2] == ("accept_external", SENDER)
    assert accept[2] == (BranchTarget(AGENT_ID, BRANCH_ID),)
    assert accept[3].text == "执行"
    assert accept[4] == RoomAddress(PROJECT_ID, ROOM_ID)
    assert accept[5] is True
    assert runtime.calls[1] == ("read_branch", AGENT_ID, BRANCH_ID)


def test_append_rejects_bad_allow_new_and_branch() -> None:
    """受理模式必须为布尔值，目标分支标识必须可索引。"""
    runtime = FakeRoomRuntime()
    service = RoomService(runtime)
    base = {
        "project_id": PROJECT_ID,
        "room_id": ROOM_ID,
        "agent_id": AGENT_ID,
        "client_request_id": "request-1",
        "branch_id": BRANCH_ID,
        "text": "执行",
    }

    with pytest.raises(CoreError, match="Room 受理模式无效") as error:
        service.append(**base, allow_new=1)
    assert error.value.code == "INVALID_ARGUMENT"

    with pytest.raises(CoreError, match="Room 投递分支标识无效") as error:
        service.append(**{**base, "branch_id": "bad id!"}, allow_new=True)
    assert error.value.code == "INVALID_ARGUMENT"
    assert runtime.calls == []


def test_check_branch_returns_writable_head() -> None:
    """投递前检查目标分支可写并返回当前链头。"""
    runtime = FakeRoomRuntime()
    outcome = RoomService(runtime).check_branch(agent_id=AGENT_ID, branch_id=BRANCH_ID)

    assert outcome.effect == "NO_EFFECT"
    assert outcome.value == {"branch_id": BRANCH_ID, "head_node_id": HEAD_ID}
    assert runtime.calls == [("require_writable", AGENT_ID, BRANCH_ID)]


def test_read_paginates_new_turns_after_archive_cutoff() -> None:
    """无游标时跳过已归档旧轮次，超出页上限时给出往前读取的游标。"""
    runtime = FakeRoomRuntime()
    runtime.through = 5
    runtime.page = tuple(
        make_turn(f"turn-{sequence}", sequence, text=f"消息{sequence}")
        for sequence in range(26, 5, -1)
    )
    service = RoomService(runtime)

    outcome = service.read(project_id=PROJECT_ID, room_id=ROOM_ID, summary=False)

    turns = outcome.value["turns"]
    assert [turn["sequence"] for turn in turns] == [str(i) for i in range(7, 27)]
    assert outcome.value["next_before"] == "7"
    assert outcome.value["archive_through"] == "5"
    assert outcome.effect == "NO_EFFECT"
    assert ("turns", RoomAddress(PROJECT_ID, ROOM_ID), None, 5, 21) in runtime.calls


def test_read_includes_archived_rows_when_cursor_is_older() -> None:
    """显式游标落在归档边界之前时，保留从最早轮次开始的连续历史。"""
    runtime = FakeRoomRuntime()
    runtime.through = 5
    runtime.page = (make_turn("turn-7", 7), make_turn("turn-6", 6))
    outcome = RoomService(runtime).read(
        project_id=PROJECT_ID,
        room_id=ROOM_ID,
        before="3",
        summary=True,
    )

    assert [turn["sequence"] for turn in outcome.value["turns"]] == ["6", "7"]
    assert outcome.value["next_before"] is None
    assert outcome.value["archive_through"] == "5"
    assert ("turns", RoomAddress(PROJECT_ID, ROOM_ID), 3, 0, 21) in runtime.calls
    assert not any(call[0] in ("tool_statuses", "pending_inputs") for call in runtime.calls)
    assert all(turn["detail_pending"] is True for turn in outcome.value["turns"])


def test_read_projects_pending_human_inputs_by_kind() -> None:
    """详情读取按请求种类投影人工输入，并丢弃协议之外的字段。"""
    runtime = FakeRoomRuntime()
    runtime.page = (
        make_turn("turn-3", 3, reply_text=None),
        make_turn("turn-2", 2, reply_text=None),
        make_turn("turn-1", 1, reply_text=None),
    )
    runtime.inputs = {
        ASK_KIND: {
            "turn-1": {
                "request_id": "ask-1",
                "expires_at": "2026-01-01T00:01:00Z",
                "prompt": {"questions": [{"id": "q1", "text": "确认？"}], "ignored": 1},
            }
        },
        ROOM_INPUT_WORKSPACE_WRITE: {
            "turn-2": {
                "request_id": "write-1",
                "expires_at": "2026-01-01T00:02:00Z",
                "prompt": {
                    "file_path": "a.txt",
                    "bytes": 12,
                    "overwrite": True,
                    "preview": "内容",
                    "truncated": False,
                    "ignored": 1,
                },
            }
        },
        ROOM_INPUT_WORKSPACE_SHELL: {
            "turn-3": {
                "request_id": "shell-1",
                "expires_at": "2026-01-01T00:03:00Z",
                "prompt": {
                    "command": "ls",
                    "cwd": "/tmp",
                    "read_roots": ["/tmp"],
                    "write_roots": [],
                    "timeout_ms": 5000,
                    "ignored": 1,
                },
            }
        },
    }

    outcome = RoomService(runtime).read(project_id=PROJECT_ID, room_id=ROOM_ID)
    turns = {turn["sequence"]: turn for turn in outcome.value["turns"]}

    assert turns["1"]["human_input"] == {
        "request_id": "ask-1",
        "expires_at": "2026-01-01T00:01:00Z",
        "questions": [{"id": "q1", "text": "确认？"}],
    }
    assert turns["2"]["human_input"] == {
        "kind": ROOM_INPUT_WORKSPACE_WRITE,
        "request_id": "write-1",
        "expires_at": "2026-01-01T00:02:00Z",
        "file_path": "a.txt",
        "bytes": 12,
        "overwrite": True,
        "preview": "内容",
        "truncated": False,
    }
    assert turns["3"]["human_input"] == {
        "kind": ROOM_INPUT_WORKSPACE_SHELL,
        "request_id": "shell-1",
        "expires_at": "2026-01-01T00:03:00Z",
        "command": "ls",
        "cwd": "/tmp",
        "read_roots": ["/tmp"],
        "write_roots": [],
        "timeout_ms": 5000,
    }


def test_read_detail_chunks_payload_and_checks_version() -> None:
    """详情按字节预算分段返回；版本摘要允许客户端发现内容变化。"""
    runtime = FakeRoomRuntime()
    runtime.turn_record = make_turn(text="x" * 30_000)
    payload = encode_room_payload(turn_detail_wire(runtime.turn_record, {}, {}))
    version = sha256(payload).hexdigest()
    service = RoomService(runtime)

    first = service.read(
        project_id=PROJECT_ID,
        room_id=ROOM_ID,
        detail={
            "agent_id": AGENT_ID,
            "turn_id": TURN_ID,
            "offset": 0,
            "version": version,
        },
    )

    assert first.effect == "NO_EFFECT"
    assert first.value["offset"] == 0
    assert first.value["next_offset"] == DETAIL_BYTES
    assert first.value["version"] == version
    assert b64decode(first.value["data"]) == payload[:DETAIL_BYTES]

    second = service.read(
        project_id=PROJECT_ID,
        room_id=ROOM_ID,
        detail={
            "agent_id": AGENT_ID,
            "turn_id": TURN_ID,
            "offset": first.value["next_offset"],
            "version": version,
        },
    )
    assert b64decode(second.value["data"]) == payload[DETAIL_BYTES:]
    assert second.value["next_offset"] is None


def test_read_detail_rejects_stale_wrong_room_and_out_of_range() -> None:
    """详情读取区分版本失效、Room 归属错误与越界偏移。"""
    runtime = FakeRoomRuntime()
    service = RoomService(runtime)
    payload = encode_room_payload(turn_detail_wire(runtime.turn_record, {}, {}))
    version = sha256(payload).hexdigest()
    base = {"agent_id": AGENT_ID, "turn_id": TURN_ID, "offset": 0}

    with pytest.raises(CoreError, match="轮次详情已更新") as error:
        service.read(
            project_id=PROJECT_ID,
            room_id=ROOM_ID,
            detail={**base, "version": "0" * 64},
        )
    assert error.value.code == "STALE_REFERENCE"

    runtime.turn_record = make_turn(room_id="other-room")
    with pytest.raises(CoreError, match="Room 内没有该轮次") as error:
        service.read(project_id=PROJECT_ID, room_id=ROOM_ID, detail={**base, "version": version})
    assert error.value.code == "NOT_FOUND"

    runtime.turn_record = make_turn()
    with pytest.raises(CoreError, match="Room 详情偏移超出范围") as error:
        service.read(
            project_id=PROJECT_ID,
            room_id=ROOM_ID,
            detail={
                **base,
                "offset": len(encode_room_payload(turn_detail_wire(runtime.turn_record, {}, {}))),
                "version": version,
            },
        )
    assert error.value.code == "INVALID_ARGUMENT"


@pytest.mark.parametrize(
    ("detail", "message"),
    [
        ({"agent_id": AGENT_ID, "turn_id": TURN_ID}, "Room 详情参数无效"),
        ({"agent_id": AGENT_ID, "turn_id": TURN_ID, "offset": -1}, "Room 详情偏移无效"),
        ({"agent_id": AGENT_ID, "turn_id": TURN_ID, "offset": 1}, "Room 详情偏移无效"),
        ({"agent_id": "bad id!", "turn_id": TURN_ID, "offset": 0}, "Agent 标识无效"),
        ({"agent_id": AGENT_ID, "turn_id": "bad id!", "offset": 0}, "轮次标识无效"),
    ],
)
def test_read_detail_rejects_invalid_addresses(detail, message) -> None:
    """详情地址、偏移与标识在触达运行时前即被拒绝。"""
    runtime = FakeRoomRuntime()
    with pytest.raises(CoreError, match=message) as error:
        RoomService(runtime).read(project_id=PROJECT_ID, room_id=ROOM_ID, detail=detail)
    assert error.value.code == "INVALID_ARGUMENT"
    assert runtime.calls == []


def test_read_rejects_detail_combined_with_page_mode() -> None:
    """详情读取与分页参数互斥，摘要开关必须为布尔值。"""
    runtime = FakeRoomRuntime()
    service = RoomService(runtime)
    detail = {"agent_id": AGENT_ID, "turn_id": TURN_ID, "offset": 0}
    with pytest.raises(CoreError, match="Room 详情不可与分页模式同时使用"):
        service.read(project_id=PROJECT_ID, room_id=ROOM_ID, before="1", detail=detail)
    with pytest.raises(CoreError, match="Room 详情不可与分页模式同时使用"):
        service.read(project_id=PROJECT_ID, room_id=ROOM_ID, summary=True, detail=detail)
    with pytest.raises(CoreError, match="Room 摘要模式无效"):
        service.read(project_id=PROJECT_ID, room_id=ROOM_ID, summary=1)
    with pytest.raises(CoreError, match="轮次历史游标无效"):
        service.read(project_id=PROJECT_ID, room_id=ROOM_ID, before="abc")
    assert runtime.calls == []


def test_archive_reports_changed_effect() -> None:
    """归档仅在确实推进水位时报告发生效果。"""
    runtime = FakeRoomRuntime()
    service = RoomService(runtime)

    changed = service.archive(project_id=PROJECT_ID, room_id=ROOM_ID)
    assert changed.value == {"changed": True}
    assert changed.effect == "EFFECT_OCCURRED"

    runtime.archive_changed = False
    unchanged = service.archive(project_id=PROJECT_ID, room_id=ROOM_ID)
    assert unchanged.value == {"changed": False}
    assert unchanged.effect == "NO_EFFECT"
    assert runtime.calls == [
        ("archive_history", RoomAddress(PROJECT_ID, ROOM_ID)),
        ("archive_history", RoomAddress(PROJECT_ID, ROOM_ID)),
    ]


def test_respond_normalizes_and_reports_effect() -> None:
    """答复按请求种类选择归一化器，并保留幂等回放效果。"""
    runtime = FakeRoomRuntime()
    service = RoomService(runtime)

    outcome = service.respond(
        project_id=PROJECT_ID,
        room_id=ROOM_ID,
        agent_id=AGENT_ID,
        request_id="ask-1",
        answers=["确认"],
    )
    assert outcome.value == {"accepted": True}
    assert outcome.effect == "EFFECT_OCCURRED"
    assert runtime.calls[-1] == (
        "respond",
        RoomAddress(PROJECT_ID, ROOM_ID),
        AGENT_ID,
        "ask-1",
        ["确认"],
        ROOM_INPUT_ASK,
        ask_answers,
    )

    runtime.respond_result = ({"accepted": True}, False)
    approval = service.respond(
        project_id=PROJECT_ID,
        room_id=ROOM_ID,
        agent_id=AGENT_ID,
        request_id="write-1",
        answers={},
        kind=ROOM_INPUT_WORKSPACE_WRITE,
    )
    assert approval.effect == "NO_EFFECT"
    assert runtime.calls[-1][5:] == (ROOM_INPUT_WORKSPACE_WRITE, approval_answer)


def test_respond_rejects_unknown_kind_and_missing_approval() -> None:
    """未知人工输入种类与未给出的批准决定不得进入运行时。"""
    runtime = FakeRoomRuntime()
    service = RoomService(runtime)

    with pytest.raises(CoreError, match="人类输入请求种类无效") as error:
        service.respond(
            project_id=PROJECT_ID,
            room_id=ROOM_ID,
            agent_id=AGENT_ID,
            request_id="ask-1",
            answers=[],
            kind="bogus",
        )
    assert error.value.code == "INVALID_ARGUMENT"

    with pytest.raises(CoreError, match="请提交明确的批准或拒绝") as error:
        service.respond(
            project_id=PROJECT_ID,
            room_id=ROOM_ID,
            agent_id=AGENT_ID,
            request_id="write-1",
            answers=None,
            kind=ROOM_INPUT_WORKSPACE_WRITE,
        )
    assert error.value.code == "INVALID_ARGUMENT"
    assert runtime.calls == []


def test_detail_by_delivery_before_consumption_does_not_invent_turn() -> None:
    """未消费的消息可查正文，不挂接轮次工具和人工输入，也不能跨房间读取。"""
    runtime = FakeRoomRuntime()
    turn = make_turn(reply_text=None)
    delivery = replace(
        turn.delivery,
        state=DeliveryState.PENDING,
        position=None,
        instance_id=None,
        started_at=None,
        finished_at=None,
        pause_mode=None,
    )
    runtime.delivery_record = DeliveryView(None, turn.message, delivery, None)
    detail = {"agent_id": AGENT_ID, "delivery_id": delivery.delivery_id, "offset": 0}
    service = RoomService(runtime)
    page = service.read(project_id=PROJECT_ID, room_id=ROOM_ID, detail=detail)
    row = json.loads(b64decode(page.value["data"]))
    assert row["turn_id"] is None
    assert row["text"] == "执行"
    assert "human_input" not in row and "tool_calls" not in row
    assert ("delivery", AGENT_ID, delivery.delivery_id) in runtime.calls
    with pytest.raises(CoreError) as missing:
        service.read(project_id=PROJECT_ID, room_id="other", detail=detail)
    assert missing.value.code == "NOT_FOUND"
    with pytest.raises(CoreError) as ambiguous:
        service.read(project_id=PROJECT_ID, room_id=ROOM_ID, detail={**detail, "turn_id": TURN_ID})
    assert ambiguous.value.code == "INVALID_ARGUMENT"
