"""受理、派发前核对与登记的业务规则。两次本地提交之间不持有事务。"""

from collections.abc import Callable
from dataclasses import dataclass, replace

from ...entity.common import StorageError, SubjectError
from ...entity.creation import (
    Accepted,
    CoreReceipt,
    CreationError,
    CreationInput,
    CreationState,
    Intent,
)
from ...entity.identifiers import request_key, resource_id, text
from ...entity.project_agents import (
    ProjectAgent,
    ProjectAgentCreateInputDTO,
    ProjectAgentCreateOutputDTO,
)
from .assembly import assemble, identity
from .ports import CreationStore


def _pending() -> SubjectError:
    return SubjectError("CREATION_PENDING", "创建回执与原意图或关系不符，请核对原请求")


def _normalize(request: ProjectAgentCreateInputDTO) -> ProjectAgentCreateInputDTO:
    request_key(request.request_id)
    resource_id(request.project_id)
    resource_id(request.template_id)
    if not 0 < request.template_revision <= 2**53 - 1 or len(request.abilities or ()) > 300:
        raise SubjectError("INVALID_ARGUMENT", "模板修订或成员数量无效")
    return replace(
        request,
        name=text(request.name, 160),
        description=text(request.description, 1600, empty=True),
    )


@dataclass(frozen=True, slots=True)
class CreationRegistry:
    """前台与恢复任务共用原始意图及唯一登记规则。"""

    store: CreationStore
    new_id: Callable[[], str]

    def _current(self, body: CreationInput, agent_id: str) -> ProjectAgent:
        row = self.store.relation(resource_id(agent_id))
        if row is None or (
            row.agent_id,
            row.project_id,
            row.template_id,
            row.template_revision,
        ) != (agent_id, body.project_id, body.template_id, body.template_revision):
            raise _pending()
        return row

    def accept(
        self, principal: str, request: ProjectAgentCreateInputDTO, *, allow_new: bool = True
    ) -> Accepted:
        """先核对原号。只有新号才读取项目、指定修订并冻结创建输入。"""
        request = _normalize(request)
        with self.store.transaction():
            old = self.store.find(principal, request.request_id)
            if old is not None:
                intent = old.intent
                if not old.canonical_input or intent.identity != identity(
                    request, intent.payload.visible_abilities
                ):
                    raise SubjectError("IDEMPOTENCY_CONFLICT", "请求编号已用于不同创建参数")
                current = (
                    self._current(intent.identity, old.agent_id)
                    if old.agent_id is not None
                    else None
                )
                return Accepted(intent, False, current)
            if not allow_new:
                raise SubjectError("CREATION_PAUSED", "项目 Agent 创建已暂停，未受理新请求")
            if self.store.project_archived(request.project_id):
                raise SubjectError("PROJECT_ARCHIVED", "请先恢复已归档的项目")
            snapshot = self.store.template(request.template_id, request.template_revision)
            if snapshot is None:
                raise SubjectError("NOT_FOUND", "模板或修订不存在")
            if snapshot.archived_at is not None:
                raise SubjectError("TEMPLATE_ARCHIVED", "请先启用模板再创建 Agent")
            body, payload = assemble(request, snapshot, self.new_id())
            intent = Intent(principal, request.request_id, body, payload)
            self.store.insert(intent)
            return Accepted(intent, True)

    def _state(self, intent: Intent) -> CreationState:
        state = self.store.state(intent)
        if state is None or state.intent != intent:
            raise _pending()
        return state

    def check_dispatch(self, intent: Intent) -> None:
        """派发前复查原输入与归档状态，不能据此重新创建已登记身份。"""
        try:
            state = self._state(intent)
        except StorageError as exc:
            raise SubjectError("CREATION_PENDING", "无法核对派发条件，已停止派发") from exc
        if state.project_archived or state.template_archived or state.agent_id is not None:
            raise SubjectError(
                "CREATION_PENDING", "项目或模板已归档，或关系已变化，停止派发并保留原意图"
            )

    def register(self, intent: Intent, receipt: CoreReceipt) -> ProjectAgentCreateOutputDTO:
        """归档只阻止新派发。受信的原号回执可以补登，但不能换绑或覆盖退役身份。"""
        if receipt.request_id != intent.payload.request_id:
            raise _pending()
        try:
            agent = resource_id(receipt.agent_id)
        except SubjectError as exc:
            raise _pending() from exc
        try:
            with self.store.transaction():
                existing = self._state(intent).agent_id
                if existing is not None:
                    if existing != agent:
                        raise _pending()
                    return ProjectAgentCreateOutputDTO(self._current(intent.identity, agent), False)
                if self.store.occupied(agent):
                    raise _pending()
                self.store.attach(intent, agent)
                return ProjectAgentCreateOutputDTO(self._current(intent.identity, agent), True)
        except StorageError as exc:
            raise CreationError(
                "CREATION_PENDING", "登记结果待确认，请保留原请求", "UNKNOWN"
            ) from exc
