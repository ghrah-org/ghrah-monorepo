# SPDX-License-Identifier: Apache-2.0
"""登记契约与执行入口的一对一映射。"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from inspect import iscoroutinefunction, signature
from types import MappingProxyType
from typing import get_type_hints

from ..entity import registry_dto as dto
from ..entity.context import CallContext
from . import decode
from .actions import Action
from .facades.registry import RegistryFacade


@dataclass(frozen=True, slots=True)
class RouteSpec:
    """显式固定每个动作的归属、类型与处理方法。"""

    action: Action
    scheme: str
    input_type: type
    output_type: type
    decoder: Callable
    handler: Callable


def index(specs: tuple[RouteSpec, ...]) -> Mapping[Action, RouteSpec]:
    """查重并检查处理方法签名，禁止后项覆盖前项。"""
    result = {}
    for spec in specs:
        if spec.action in result:
            raise ValueError(f"重复动作 {spec.action}")
        if (
            not isinstance(spec.action, Action)
            or spec.handler is not getattr(RegistryFacade, spec.action.value, None)
            or not iscoroutinefunction(spec.handler)
            or tuple(signature(spec.handler).parameters) != ("self", "context", "data")
            or get_type_hints(spec.handler)
            != {"context": CallContext, "data": spec.input_type, "return": spec.output_type}
            or get_type_hints(spec.decoder)["return"] is not spec.input_type
        ):
            raise ValueError(f"动作处理方法与契约不符 {spec.action}")
        result[spec.action] = spec
    if set(result) != set(Action):
        raise ValueError(f"缺少动作 {set(Action) - set(result)}")
    return MappingProxyType(result)


ROUTES = index(
    (
        RouteSpec(
            Action.REGISTER,
            "observer",
            dto.RegisterInputDTO,
            dto.RegisterOutputDTO,
            decode.register,
            RegistryFacade.register,
        ),
        RouteSpec(
            Action.READY,
            "lifecycle",
            dto.ReadyInputDTO,
            dto.ReadyOutputDTO,
            decode.ready,
            RegistryFacade.ready,
        ),
        RouteSpec(
            Action.ADMIT,
            "lifecycle",
            dto.AdmitInputDTO,
            dto.AdmitOutputDTO,
            decode.admit,
            RegistryFacade.admit,
        ),
        RouteSpec(
            Action.WITHDRAW,
            "lifecycle",
            dto.WithdrawInputDTO,
            dto.WithdrawOutputDTO,
            decode.withdraw,
            RegistryFacade.withdraw,
        ),
    )
)
