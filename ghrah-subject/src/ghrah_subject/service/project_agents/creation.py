"""受理、派发、登记。相同输入先核对历史键，再共享在途调用。"""

import asyncio

from ...entity.common import CallContext, SubjectError
from ...entity.creation import CreationError, Effect, Intent
from ...entity.project_agents import ProjectAgentCreateInputDTO, ProjectAgentCreateOutputDTO
from .ports import CoreAgents, CreationStore


class AgentCreation:
    def __init__(self, store: CreationStore, core: CoreAgents) -> None:
        self._store = store
        self._core = core
        self._pending: dict[str, asyncio.Future[ProjectAgentCreateOutputDTO]] = {}

    async def create(
        self, ctx: CallContext, request: ProjectAgentCreateInputDTO
    ) -> ProjectAgentCreateOutputDTO:
        """同号异参在等待前拒绝。等待者取消不撤销原调用。"""
        if not ctx.principal:
            raise SubjectError("ACCESS_DENIED", "缺少受信主体")
        accepted = self._store.accept(ctx.principal, request)
        if accepted.relation is not None:
            return ProjectAgentCreateOutputDTO(accepted.relation, False)
        key = accepted.intent.payload.request_id
        if current := self._pending.get(key):
            result = await asyncio.shield(current)
            return ProjectAgentCreateOutputDTO(result.value, False)
        future = self._pending[key] = asyncio.get_running_loop().create_future()
        try:
            result = await self._dispatch(ctx, accepted.intent, accepted.created)
            future.set_result(result)
            return result
        except asyncio.CancelledError:
            future.cancel()
            raise
        except Exception as exc:
            future.set_exception(exc)
            future.exception()
            raise
        finally:
            del self._pending[key]

    async def _dispatch(
        self, ctx: CallContext, intent: Intent, created: bool
    ) -> ProjectAgentCreateOutputDTO:
        effect: Effect = "NO_EFFECT"

        def check() -> None:
            self._store.check_dispatch(intent)

        try:
            check()
            receipt = await self._core.create(ctx, intent, check)
            effect = receipt.effect
            registered = self._store.register(intent, receipt)
            return ProjectAgentCreateOutputDTO(
                registered.value, created or registered.changed or effect == "EFFECT_OCCURRED"
            )
        except SubjectError as exc:
            if created or effect == "EFFECT_OCCURRED":
                effect = "EFFECT_OCCURRED"
            elif isinstance(exc, CreationError) and effect == "NO_EFFECT":
                effect = exc.effect
            raise CreationError(exc.code, str(exc), effect) from exc
