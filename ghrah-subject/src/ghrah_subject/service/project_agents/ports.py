"""创建服务只依赖短事务和受信 Core 创建端口。"""

from collections.abc import Callable
from typing import Protocol

from ...entity.common import CallContext
from ...entity.creation import Accepted, CommittedCreation, CoreReceipt, Intent
from ...entity.project_agents import ProjectAgentCreateInputDTO, ProjectAgentCreateOutputDTO


class CreationStore(Protocol):
    def accept(
        self, principal: str, request: ProjectAgentCreateInputDTO, *, allow_new: bool = True
    ) -> Accepted: ...
    def pending_keys(self, after: str | None, limit: int) -> tuple[str, ...]: ...
    def load_pending(self, key: str) -> Intent | None: ...
    def check_dispatch(self, intent: Intent) -> None: ...
    def register(self, intent: Intent, receipt: CoreReceipt) -> ProjectAgentCreateOutputDTO: ...


class CreationReader(Protocol):
    """只有合法的 absent 回执才返回 None。"""

    async def lookup_creation(self, request_id: str) -> CommittedCreation | None: ...


class CoreAgents(CreationReader, Protocol):
    async def create(
        self, ctx: CallContext, intent: Intent, before_send: Callable[[], None]
    ) -> CoreReceipt: ...
