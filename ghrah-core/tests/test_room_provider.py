"""Room Provider 兼容门面的单元测试：参数绑定、归属核对与结果信封。"""

import pytest
from ghrah.bootstrap.room_provider import RoomProvider
from ghrah.entity.common import ActionOutcome
from ghrah.entity.messages import ROOM_APPEND, ROOM_READ
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL

AGENT_ID = "agent-1"
BRANCH_ID = "branch-1"
PROJECT_ID = "project-1"
ROOM_ID = "room-1"


class FakeAgentDirectory:
    """记录 Provider 门面对 Agent 归属的核对。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def require_owner(self, principal: str, agent_id: str) -> None:
        self.calls.append((principal, agent_id))


class FakeCore:
    """RoomProvider 只需暴露 Agent 归属事实。"""

    def __init__(self) -> None:
        self.agents = FakeAgentDirectory()


class RecordingService:
    """记录 Provider 门面转发给应用服务的调用并返回固定结果。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def append(self, **kwargs) -> ActionOutcome:
        self.calls.append(("append", kwargs))
        return ActionOutcome({"created": True}, "EFFECT_OCCURRED")

    def check_branch(self, **kwargs) -> ActionOutcome:
        self.calls.append(("check_branch", kwargs))
        return ActionOutcome({"branch_id": BRANCH_ID}, "NO_EFFECT")

    def read(self, **kwargs) -> ActionOutcome:
        self.calls.append(("read", kwargs))
        return ActionOutcome({"turns": []}, "NO_EFFECT")

    def archive(self, **kwargs) -> ActionOutcome:
        self.calls.append(("archive", kwargs))
        return ActionOutcome({"changed": True}, "EFFECT_OCCURRED")

    def respond(self, **kwargs) -> ActionOutcome:
        self.calls.append(("respond", kwargs))
        return ActionOutcome({"accepted": True}, "EFFECT_OCCURRED")


def test_room_provider_checks_owner_and_adapts_result_envelope() -> None:
    """旧 Provider 入口先绑定参数并核对归属，再转成旧结果信封。"""
    core = FakeCore()
    service = RecordingService()
    provider = RoomProvider(core, service=service)

    result = provider.invoke(
        ROOM_APPEND,
        {
            "project_id": PROJECT_ID,
            "room_id": ROOM_ID,
            "agent_id": AGENT_ID,
            "client_request_id": "request-1",
            "allow_new": True,
            "branch_id": BRANCH_ID,
            "text": "执行",
            "purpose": "targeted",
            "target_turn_id": "turn-1",
        },
    )

    assert result.value == {"created": True}
    assert result.reported_effect == "EFFECT_OCCURRED"
    assert core.agents.calls == [(SUBJECT_PRINCIPAL, AGENT_ID)]
    assert service.calls == [
        (
            "append",
            {
                "project_id": PROJECT_ID,
                "room_id": ROOM_ID,
                "agent_id": AGENT_ID,
                "client_request_id": "request-1",
                "allow_new": True,
                "branch_id": BRANCH_ID,
                "text": "执行",
                "purpose": "targeted",
                "target_turn_id": "turn-1",
                "blocks": None,
            },
        )
    ]

    read = provider.invoke(ROOM_READ, {"project_id": PROJECT_ID, "room_id": ROOM_ID})
    assert read.value == {"turns": []}
    assert read.reported_effect == "NO_EFFECT"
    assert core.agents.calls == [(SUBJECT_PRINCIPAL, AGENT_ID)]
    assert service.calls[-1] == (
        "read",
        {
            "project_id": PROJECT_ID,
            "room_id": ROOM_ID,
            "before": None,
            "summary": False,
            "detail": None,
        },
    )


def test_room_provider_rejects_bad_shape_before_owner_check() -> None:
    """旧调用缺少必填字段时在归属查询之前返回统一参数错误。"""
    core = FakeCore()
    service = RecordingService()
    provider = RoomProvider(core, service=service)

    with pytest.raises(CoreError, match="Room 消息请求参数无效") as error:
        provider.invoke(ROOM_APPEND, {"project_id": PROJECT_ID, "agent_id": AGENT_ID})
    assert error.value.code == "INVALID_ARGUMENT"
    assert core.agents.calls == []
    assert service.calls == []


def test_room_provider_direct_methods_keep_legacy_bypass_of_owner_check() -> None:
    """兼容的直调方法保持旧门面语义：仅 invoke 入口核对归属。"""
    core = FakeCore()
    service = RecordingService()
    provider = RoomProvider(core, service=service)

    result = provider.check_branch(agent_id=AGENT_ID, branch_id=BRANCH_ID)
    assert result.value == {"branch_id": BRANCH_ID}
    assert result.reported_effect == "NO_EFFECT"
    assert core.agents.calls == []
    assert service.calls == [("check_branch", {"agent_id": AGENT_ID, "branch_id": BRANCH_ID})]


def test_room_provider_forwards_answer_kind_and_scope() -> None:
    """即使回答为取消，也应保留目的房间、接收人和问题种类。"""
    from ghrah.entity.messages import ROOM_RESPOND

    core, service = FakeCore(), RecordingService()
    arguments = {
        "project_id": PROJECT_ID,
        "room_id": ROOM_ID,
        "agent_id": AGENT_ID,
        "request_id": "ask-1",
        "answers": None,
        "kind": "ask",
    }
    result = RoomProvider(core, service).invoke(ROOM_RESPOND, arguments)
    assert core.agents.calls == [(SUBJECT_PRINCIPAL, AGENT_ID)]
    assert service.calls == [("respond", arguments)]
    assert result.reported_effect == "EFFECT_OCCURRED"
