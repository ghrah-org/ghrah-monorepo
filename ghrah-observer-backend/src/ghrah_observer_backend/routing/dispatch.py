# SPDX-License-Identifier: Apache-2.0
"""边界解码和单次分派。"""

from ..entity.context import CallContext, RegistryOutputError
from ..entity.registry_dto import (
    AdmitOutputDTO,
    ReadyOutputDTO,
    RegisterInputDTO,
    RegisterOutputDTO,
    WithdrawOutputDTO,
)
from .actions import Action
from .facades.registry import RegistryFacade
from .routes import RouteSpec


async def dispatch(
    facade: RegistryFacade, spec: RouteSpec, context: CallContext, args: dict, max_body: int
) -> AdmitOutputDTO | ReadyOutputDTO | RegisterOutputDTO | WithdrawOutputDTO:
    """按路由解码请求，并在交付前核对动作结果和效果证据。"""
    data = spec.decoder(args, max_body)
    result = await spec.handler(facade, context, data)
    if type(result) is not spec.output_type:
        raise RegistryOutputError("NO_EFFECT" if spec.action is Action.READY else "UNKNOWN")
    if isinstance(result, ReadyOutputDTO):
        url = result.observer_url
        if (
            type(url) is not str
            or not url.strip()
            or type(result.effect) is not str
            or result.effect != "NO_EFFECT"
        ):
            raise RegistryOutputError("NO_EFFECT")
        return result

    # 不能把矛盾的回包当成可安全重发的依据。保留已报告的提交，其余按未知处理。
    if type(result.effect) is not str or result.effect not in ("EFFECT_OCCURRED", "NO_EFFECT"):
        raise RegistryOutputError
    occurred = result.effect == "EFFECT_OCCURRED"
    failure = "EFFECT_OCCURRED" if occurred else "UNKNOWN"
    if isinstance(result, RegisterOutputDTO):
        if result.registered is not True or not isinstance(data, RegisterInputDTO):
            raise RegistryOutputError(failure)
        # 兼容登记只回 registered，变更证据仍由 Provider 单独交付。
        expected = occurred if data.generation is not None else None
        if result.changed is not expected:
            raise RegistryOutputError(failure)
    elif isinstance(result, AdmitOutputDTO):
        if result.admitted is not occurred:
            raise RegistryOutputError(failure)
    elif isinstance(result, WithdrawOutputDTO):
        if result.withdrawn is not occurred:
            raise RegistryOutputError(failure)
    else:
        raise RegistryOutputError
    return result
