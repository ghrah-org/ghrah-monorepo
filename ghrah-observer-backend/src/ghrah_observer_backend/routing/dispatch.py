# SPDX-License-Identifier: Apache-2.0
"""边界解码和单次分派。"""

from ..entity.context import CallContext
from ..entity.registry_dto import (
    AdmitOutputDTO,
    ReadyOutputDTO,
    RegisterOutputDTO,
    WithdrawOutputDTO,
)
from .facades.registry import RegistryFacade
from .routes import RouteSpec


async def dispatch(
    facade: RegistryFacade, spec: RouteSpec, context: CallContext, args: dict, max_body: int
) -> AdmitOutputDTO | ReadyOutputDTO | RegisterOutputDTO | WithdrawOutputDTO:
    """只向门面交付已验证的输入。"""
    data = spec.decoder(args, max_body)
    result = await spec.handler(facade, context, data)
    if not isinstance(result, spec.output_type):
        raise TypeError(f"输出类型与契约不符 {spec.action}")
    return result
