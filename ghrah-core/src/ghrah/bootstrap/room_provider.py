"""兼容旧 Kernel Provider 调用约定的 Room 适配器；业务规则在 RoomService。"""

from inspect import signature
from typing import Any

from ghrah.adapters.messages.rooms import RoomRuntimeAdapter
from ghrah.entity.common import ActionOutcome
from ghrah.entity.messages import (
    ROOM_APPEND,
    ROOM_ARCHIVE,
    ROOM_CHECK,
    ROOM_INPUT_ASK,
    ROOM_READ,
    ROOM_RESPOND,
)
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah.service.messages.rooms import RoomService
from ghrah_kernel.provider import ProviderResult


class RoomProvider:
    """校验 Room 请求形状与归属，再把动作转给 RoomService。"""

    def __init__(self, core: Any, service: RoomService | None = None) -> None:
        """绑定 Core 的归属事实，并装配默认的 Room 运行时适配器。"""
        self._agents = core.agents
        self._service = service or RoomService(RoomRuntimeAdapter(core))
        self._handlers = {
            ROOM_APPEND: self.append,
            ROOM_READ: self.read,
            ROOM_CHECK: self.check_branch,
            ROOM_ARCHIVE: self.archive,
            ROOM_RESPOND: self.respond,
        }

    def invoke(self, action: str, arguments: dict) -> ProviderResult:
        """绑定 Room 请求字段并核对受信主体对目标 Agent 的归属。"""
        handler = self._handlers[action]
        try:
            signature(handler).bind(**arguments)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "Room 消息请求参数无效") from exc
        if "agent_id" in arguments:
            self._agents.require_owner(SUBJECT_PRINCIPAL, arguments["agent_id"])
        return handler(**arguments)

    def append(
        self,
        *,
        project_id: str,
        room_id: str,
        agent_id: str,
        client_request_id: str,
        allow_new: bool,
        branch_id: str,
        text: str = "",
        blocks: list | None = None,
        purpose: str = "task",
        target_turn_id: str | None = None,
    ) -> ProviderResult:
        """受理已核定的单收件人文本，或回放已提交的回执。"""
        return _result(
            self._service.append(
                project_id=project_id,
                room_id=room_id,
                agent_id=agent_id,
                client_request_id=client_request_id,
                allow_new=allow_new,
                branch_id=branch_id,
                text=text,
                blocks=blocks,
                purpose=purpose,
                target_turn_id=target_turn_id,
            )
        )

    def check_branch(self, *, agent_id: str, branch_id: str) -> ProviderResult:
        """确认目标分支可写，并向 Branch 调用者返回当前链头。"""
        return _result(self._service.check_branch(agent_id=agent_id, branch_id=branch_id))

    def read(
        self,
        *,
        project_id: str,
        room_id: str,
        before: str | None = None,
        summary: bool = False,
        detail: dict | None = None,
    ) -> ProviderResult:
        """读取轮次摘要页，或按偏移读取指定轮次的详情。"""
        return _result(
            self._service.read(
                project_id=project_id,
                room_id=room_id,
                before=before,
                summary=summary,
                detail=detail,
            )
        )

    def archive(self, *, project_id: str, room_id: str) -> ProviderResult:
        """手动归档已完成的旧轮次。"""
        return _result(self._service.archive(project_id=project_id, room_id=room_id))

    def respond(
        self,
        *,
        project_id: str,
        room_id: str,
        agent_id: str,
        request_id: str,
        answers: list | dict | None,
        kind: str = ROOM_INPUT_ASK,
    ) -> ProviderResult:
        """提交答复并按原分支队首预约继续。"""
        return _result(
            self._service.respond(
                project_id=project_id,
                room_id=room_id,
                agent_id=agent_id,
                request_id=request_id,
                answers=answers,
                kind=kind,
            )
        )


def _result(outcome: ActionOutcome) -> ProviderResult:
    """把 Room 应用服务的中性结果信封适配为旧 Provider 结果。"""
    return ProviderResult(outcome.value, outcome.effect)
