"""创建服务只依赖短事务和受信 Core 创建端口。"""

from collections.abc import Callable
from typing import Protocol

from ...entity.common import CallContext
from ...entity.creation import Accepted, CoreReceipt, Intent
from ...entity.project_agents import ProjectAgentCreateInputDTO, ProjectAgentCreateOutputDTO


class CreationStore(Protocol):
    def accept(self, principal: str, request: ProjectAgentCreateInputDTO) -> Accepted: ...
    def check_dispatch(self, intent: Intent) -> None: ...
    def register(self, intent: Intent, receipt: CoreReceipt) -> ProjectAgentCreateOutputDTO: ...


class CoreAgents(Protocol):
    async def create(
        self, ctx: CallContext, intent: Intent, before_send: Callable[[], None]
    ) -> CoreReceipt: ...
