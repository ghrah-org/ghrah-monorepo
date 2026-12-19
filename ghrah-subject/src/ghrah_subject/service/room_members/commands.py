"""成员写入在核定分支前后分别核对资格，不跨远程调用持有写事务。"""

from dataclasses import dataclass

from ...entity.common import CallContext, SubjectError
from ...entity.identifiers import resource_id
from ...entity.room_members import (
    MemberChange,
    MemberRevision,
    Membership,
    MemberState,
    RoomMemberAddInputDTO,
    RoomMemberAddOutputDTO,
    RoomMemberRemoveInputDTO,
    RoomMemberRemoveOutputDTO,
    RoomMemberSetDefaultBranchInputDTO,
    RoomMemberSetDefaultBranchOutputDTO,
)
from .ports import (
    MemberBranches,
    MemberStateReader,
    MemberTransaction,
    MemberWriter,
    RetirementTransaction,
)


def _eligible(reader: MemberStateReader, request: MemberRevision) -> MemberState:
    resource_id(request.project_id)
    resource_id(request.room_id)
    resource_id(request.agent_id)
    if type(request.expected_revision) is not int or request.expected_revision < 0:
        raise SubjectError("INVALID_ARGUMENT", "修订无效")
    state = reader.state(request)
    if state is None:
        raise SubjectError("NOT_FOUND", "项目下没有该 Room")
    if state.project_archived:
        raise SubjectError("PROJECT_ARCHIVED", "请先恢复已归档的项目")
    if state.revision != request.expected_revision:
        raise SubjectError("REVISION_CONFLICT", "记录已变化，请刷新后重试")
    if state.room_archived:
        raise SubjectError("ROOM_ARCHIVED", "请先恢复已归档的 Room")
    if state.agent_archived is None:
        raise SubjectError("NOT_FOUND", "该项目下没有此 Agent")
    if isinstance(request, RoomMemberAddInputDTO):
        if state.retiring:
            raise SubjectError("AGENT_RETIRED", "Agent 已进入删除流程")
        if state.agent_archived:
            raise SubjectError("AGENT_ARCHIVED", "请先恢复 Agent")
    elif isinstance(request, RoomMemberSetDefaultBranchInputDTO):
        if state.member is None:
            raise SubjectError("ACCESS_DENIED", "该 Agent 不是此 Room 的成员")
        if not state.member.active or state.agent_archived or state.retiring:
            raise SubjectError("ROOM_READ_ONLY", "该成员当前无法接收 Room 消息")
    return state


def _save(
    tx: MemberTransaction, request: MemberRevision, previous: Membership | None, member: Membership
) -> tuple[MemberChange, bool]:
    changed = member != previous
    if changed:
        tx.change(request, previous, member)
    return MemberChange(
        request.room_id,
        request.agent_id,
        member.default_branch_id,
        member.active,
        request.expected_revision + int(changed),
    ), changed


@dataclass(frozen=True, slots=True)
class RoomMemberCommands:
    writer: MemberWriter
    branches: MemberBranches

    def _activate(
        self, request: MemberRevision, before: MemberState, branch_id: str
    ) -> tuple[MemberChange, bool]:
        with self.writer.transaction() as tx:
            current = _eligible(tx, request)
            if current.member != before.member:
                raise SubjectError("REVISION_CONFLICT", "成员关系已变化，请刷新后重试")
            return _save(tx, request, current.member, Membership(branch_id, True))

    async def add(self, request: RoomMemberAddInputDTO) -> RoomMemberAddOutputDTO:
        """显式分支优先。重入复用原引用，首次未指定时由 Core 选择。"""
        before = _eligible(self.writer, request)
        requested = request.branch_id
        if requested is None and before.member is not None:
            requested = before.member.default_branch_id
        if requested is not None:
            resource_id(requested)
        selected = await self.branches.read_branch(request.agent_id, requested)
        return RoomMemberAddOutputDTO(*self._activate(request, before, selected))

    def remove(self, request: RoomMemberRemoveInputDTO) -> RoomMemberRemoveOutputDTO:
        """允许清退已归档 Agent，保留原分支与历史。"""
        with self.writer.transaction() as tx:
            current = _eligible(tx, request).member
            if current is None:
                raise SubjectError("NOT_FOUND", "Room 内没有该成员")
            return RoomMemberRemoveOutputDTO(
                *_save(tx, request, current, Membership(current.default_branch_id, False))
            )

    async def set_default_branch(
        self, ctx: CallContext, request: RoomMemberSetDefaultBranchInputDTO
    ) -> RoomMemberSetDefaultBranchOutputDTO:
        """仅对活动且可投递的成员切换默认分支。"""
        branch = resource_id(request.branch_id)
        before = _eligible(self.writer, request)
        await self.branches.check_branch(ctx, request.agent_id, branch)
        return RoomMemberSetDefaultBranchOutputDTO(*self._activate(request, before, branch))


def retire_members(tx: RetirementTransaction, project_id: str, agent_id: str) -> None:
    """仅删除协调器可在主库收尾事务中清退，包括已归档室。"""
    if not tx.pending(resource_id(project_id), resource_id(agent_id)):
        raise SubjectError("NOT_FOUND", "缺少该项目下待完成的 Agent 删除意图")
    tx.deactivate(project_id, agent_id)
