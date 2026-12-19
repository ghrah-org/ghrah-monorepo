"""读取当前成员或显式包含已退出的成员。"""

from dataclasses import asdict, dataclass

from ...entity.common import SubjectError
from ...entity.identifiers import resource_id
from ...entity.paging import page_args, page_length
from ...entity.room_members import MemberKey, RoomMemberListInputDTO, RoomMemberListOutputDTO
from .ports import RoomMemberReader


@dataclass(frozen=True, slots=True)
class RoomMemberQueries:
    reader: RoomMemberReader

    def list(self, request: RoomMemberListInputDTO) -> RoomMemberListOutputDTO:
        """检查归属并按 Agent 标识续页。"""
        after, count = page_args(request.cursor, request.limit, request.include_removed)
        items = self.reader.members(
            resource_id(request.project_id),
            resource_id(request.room_id),
            after,
            count,
            request.include_removed,
        )
        if items is None:
            raise SubjectError("NOT_FOUND", "项目下没有该 Room")
        size = page_length((asdict(item) for item in items), request.limit)
        cursor = items[size - 1].agent_id if size < len(items) else None
        return RoomMemberListOutputDTO(items[:size], cursor)

    def chat_target(self, project_id: str, room_id: str, agent_id: str) -> tuple[str, bool]:
        """原分支可用于历史重放，只有活动成员与可用 Agent 能接收新投递。"""
        state = self.reader.state(
            MemberKey(resource_id(project_id), resource_id(room_id), resource_id(agent_id))
        )
        if state is None or state.agent_archived is None:
            raise SubjectError("NOT_FOUND", "该项目下没有此 Room 或 Agent")
        if state.member is None:
            raise SubjectError("ACCESS_DENIED", "该 Agent 不是此 Room 的成员")
        return (
            state.member.default_branch_id,
            state.member.active and not state.agent_archived and not state.retiring,
        )
