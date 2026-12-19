"""受理、派发、登记。相同输入先核对历史键，再共享在途调用。"""

import asyncio

from ...entity.common import CallContext, SubjectError
from ...entity.creation import CreationError, Effect, Intent
from ...entity.project_agents import ProjectAgentCreateInputDTO, ProjectAgentCreateOutputDTO
from .ports import CoreAgents
from .recovery import CreationRecovery
from .registry import CreationRegistry


class AgentCreation:
    def __init__(
        self,
        registry: CreationRegistry,
        core: CoreAgents,
        recovery: CreationRecovery | None = None,
        *,
        paused: bool = False,
    ) -> None:
        self._registry = registry
        self._core = core
        self._recovery = recovery
        self._paused = paused
        self._pending: dict[str, asyncio.Future[ProjectAgentCreateOutputDTO]] = {}

    async def create(
        self, ctx: CallContext, request: ProjectAgentCreateInputDTO
    ) -> ProjectAgentCreateOutputDTO:
        """同号异参在等待前拒绝。等待者取消不撤销原调用。"""
        if not ctx.principal:
            raise SubjectError("ACCESS_DENIED", "缺少受信主体")
        accepted = self._registry.accept(ctx.principal, request, allow_new=not self._paused)
        if accepted.relation is not None:
            return ProjectAgentCreateOutputDTO(accepted.relation, False)
        key = accepted.intent.payload.request_id
        if current := self._pending.get(key):
            result = await asyncio.shield(current)
            return ProjectAgentCreateOutputDTO(result.value, False)
        future = self._pending[key] = asyncio.get_running_loop().create_future()
        if self._recovery:
            self._recovery.begin(key)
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
            if self._recovery:
                self._recovery.end(key)

    async def _dispatch(
        self, ctx: CallContext, intent: Intent, created: bool
    ) -> ProjectAgentCreateOutputDTO:
        effect: Effect = "NO_EFFECT"

        def check() -> None:
            self._registry.check_dispatch(intent)

        try:
            if not created and self._recovery:
                try:
                    confirmed = await self._recovery.confirm(intent)
                except CreationError:
                    raise
                except SubjectError as exc:
                    raise CreationError("CREATION_PENDING", str(exc), "NO_EFFECT") from exc
                if confirmed is not None:
                    return confirmed
            if self._paused:
                raise SubjectError("CREATION_PENDING", "创建派发已暂停，保留原请求等待查证")
            # 仅用户明确重试且查无记录，或旧发行版没有查证动作时继续原号创建。
            check()
            receipt = await self._core.create(ctx, intent, check)
            effect = receipt.effect
            registered = self._registry.register(intent, receipt)
            return ProjectAgentCreateOutputDTO(
                registered.value, created or registered.changed or effect == "EFFECT_OCCURRED"
            )
        except SubjectError as exc:
            if created or effect == "EFFECT_OCCURRED":
                effect = "EFFECT_OCCURRED"
            elif isinstance(exc, CreationError) and effect == "NO_EFFECT":
                effect = exc.effect
            raise CreationError(exc.code, str(exc), effect) from exc
