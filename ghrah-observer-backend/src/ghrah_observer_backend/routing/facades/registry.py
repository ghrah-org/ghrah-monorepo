# SPDX-License-Identifier: Apache-2.0
"""将登记用例的变更结果映射到自有动作输出。"""

from ...entity.context import CallContext, Effect, RegistryOutputError
from ...entity.registry_dto import (
    AdmitInputDTO,
    AdmitOutputDTO,
    ReadyInputDTO,
    ReadyOutputDTO,
    RegisterInputDTO,
    RegisterOutputDTO,
    WithdrawInputDTO,
    WithdrawOutputDTO,
)
from ...service.registration import Registrations


def _effect(changed: bool) -> Effect:
    if type(changed) is not bool:
        raise RegistryOutputError
    return "EFFECT_OCCURRED" if changed else "NO_EFFECT"


class RegistryFacade:
    """所有入口共用的登记门面。"""

    def __init__(self, registrations: Registrations, observer_url: str) -> None:
        self._registrations = registrations
        self._url = observer_url

    async def ready(self, context: CallContext, data: ReadyInputDTO) -> ReadyOutputDTO:
        """读取已监听的地址。"""
        return ReadyOutputDTO(self._url, "NO_EFFECT")

    async def admit(self, context: CallContext, data: AdmitInputDTO) -> AdmitOutputDTO:
        """接纳一个服务实例。"""
        changed = await self._registrations.admit(data.service, data.domain_id, data.generation)
        return AdmitOutputDTO(changed, _effect(changed))

    async def withdraw(self, context: CallContext, data: WithdrawInputDTO) -> WithdrawOutputDTO:
        """撤回一个服务实例。"""
        changed = await self._registrations.withdraw(data.service, data.domain_id, data.generation)
        return WithdrawOutputDTO(changed, _effect(changed))

    async def register(self, context: CallContext, data: RegisterInputDTO) -> RegisterOutputDTO:
        """提交发布，保留兼容发布的返回形状。"""
        changed = await self._registrations.register(context.publisher, context.domain_id, data)
        return RegisterOutputDTO(
            True, changed if data.generation is not None else None, _effect(changed)
        )
