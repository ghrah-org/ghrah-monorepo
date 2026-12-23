"""目录命令在短事务内裁定首次创建、可写资格和修订冲突。"""

from collections.abc import Callable
from dataclasses import dataclass, replace

from ...entity.common import StorageError, SubjectError
from ...entity.identifiers import request_key, resource_id, text
from ...entity.room_directory import (
    RoomArchiveInputDTO,
    RoomArchiveOutputDTO,
    RoomCreateInputDTO,
    RoomCreateOutputDTO,
    RoomReceipt,
    RoomRecord,
    RoomRestoreInputDTO,
    RoomRestoreOutputDTO,
    RoomRevision,
    RoomUpdateInputDTO,
    RoomUpdateOutputDTO,
)
from .ports import RoomDirectoryWriter, RoomTransaction


def _writable(tx: RoomTransaction, project_id: str) -> None:
    if tx.project_archived(project_id):
        raise SubjectError("PROJECT_ARCHIVED", "请先恢复已归档的项目")


def _current(tx: RoomTransaction, request: RoomRevision) -> RoomRecord:
    _writable(tx, request.project_id)
    room = tx.current(request.project_id, request.room_id)
    if room is None:
        raise SubjectError("NOT_FOUND", "项目下没有该 Room")
    if room.revision != request.expected_revision:
        raise SubjectError("REVISION_CONFLICT", "记录已变化，请刷新后重试")
    return room


@dataclass(frozen=True, slots=True)
class RoomDirectoryCommands:
    writer: RoomDirectoryWriter
    new_id: Callable[[], str]

    def create(self, principal: str, request: RoomCreateInputDTO) -> RoomCreateOutputDTO:
        """按受信主体和请求号核对首次输入，重放不依赖当前目录或项目可写性。"""
        if not isinstance(principal, str) or not principal.strip():
            raise SubjectError("ACCESS_DENIED", "创建 Room 需要调用主体")
        resource_id(request.project_id)
        request_key(request.request_id)
        request = replace(request, name=text(request.name, 160))
        with self.writer.transaction() as tx:
            previous = tx.receipt(principal, request.request_id)
            if previous is not None:
                if not previous.canonical or previous.request != request:
                    raise SubjectError("IDEMPOTENCY_CONFLICT", "请求编号已用于不同参数")
                return RoomCreateOutputDTO(previous.value, False)
            _writable(tx, request.project_id)
            room = RoomRecord(
                resource_id(self.new_id()), request.project_id, request.name, False, 0
            )
            tx.insert(room)
            tx.remember(principal, RoomReceipt(request, room))
            return RoomCreateOutputDTO(room, True)

    def _revise(
        self, request: RoomRevision, decide: Callable[[RoomRecord], RoomRecord]
    ) -> tuple[RoomRecord, bool]:
        resource_id(request.project_id)
        resource_id(request.room_id)
        if type(request.expected_revision) is not int or request.expected_revision < 0:
            raise SubjectError("INVALID_ARGUMENT", "修订无效")
        with self.writer.transaction() as tx:
            previous = _current(tx, request)
            candidate = decide(previous)
            if candidate == previous:
                return previous, False
            updated = replace(candidate, revision=previous.revision + 1)
            if not tx.change(previous, updated):
                # 条件写落空时按同一事务内的事实重判，不能交付推算的成功回包。
                _current(tx, request)
                raise StorageError("Room 条件写入未生效")
            return updated, True

    def update(self, request: RoomUpdateInputDTO) -> RoomUpdateOutputDTO:
        """只允许修改未归档室的名称。"""
        name = text(request.name, 160)

        def rename(room: RoomRecord) -> RoomRecord:
            if room.archived:
                raise SubjectError("ROOM_ARCHIVED", "请先恢复已归档的 Room")
            return replace(room, name=name)

        return RoomUpdateOutputDTO(*self._revise(request, rename))

    def archive(self, request: RoomArchiveInputDTO) -> RoomArchiveOutputDTO:
        """归档只改变室的归档标志和修订。"""
        return RoomArchiveOutputDTO(
            *self._revise(request, lambda room: replace(room, archived=True))
        )

    def restore(self, request: RoomRestoreInputDTO) -> RoomRestoreOutputDTO:
        """项目可写且修订匹配时恢复原室。"""
        return RoomRestoreOutputDTO(
            *self._revise(request, lambda room: replace(room, archived=False))
        )
