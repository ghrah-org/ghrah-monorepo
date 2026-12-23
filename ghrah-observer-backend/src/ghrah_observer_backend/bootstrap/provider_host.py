# SPDX-License-Identifier: Apache-2.0
"""把内核核定的调用身份、资源与许可转换为登记上下文。"""

from collections.abc import Callable
from dataclasses import asdict

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig, Subject
from ghrah_kernel.provider import ProviderFault, ProviderResult

from ..entity.context import CallContext, RegistryError, RegistryOutputError
from ..registration import MAX_REQUEST_BODY_BYTES
from ..routing.actions import Action
from ..routing.dispatch import dispatch
from ..routing.facades.registry import RegistryFacade
from ..routing.routes import ROUTES


def publisher_id(component: str) -> str:
    """取得发行版服务的受信主体。"""
    return Subject("ghrah", component, "service").ref


class ProviderHost:
    """SDK 验证调用与已绑定方案的动作许可，宿主核对具体资源和来源。"""

    def __init__(
        self,
        facade: RegistryFacade,
        identities: StaticIdentityConfig,
        service_id: str,
        administrator: str,
        components: frozenset[str],
        scheme: Callable[[str], str],
    ) -> None:
        self._facade = facade
        self._identities = identities
        self._service = service_id
        self._admin = administrator
        self._publishers = {publisher_id(key): key for key in components}
        self._scheme = scheme

    def open_registry(self, context: ProviderContext, path: str) -> dict:
        """仅允许从登记方案的根打开授权资源。"""
        if (
            path != "/"
            or context.provider_object_id != "root"
            or self._scheme(context.scheme_id) != "observer"
        ):
            raise ProviderFault("NOT_FOUND", "未知 Observer 资源", effect="NO_EFFECT")
        try:
            grant = self._identities.grant(context.principal, "system", self._service)
        except ValueError as exc:
            raise ProviderFault("ACCESS_DENIED", "未授权发布者", effect="NO_EFFECT") from exc
        if (
            context.principal not in self._publishers
            or Action.REGISTER not in grant["allowed_actions"]
        ):
            raise ProviderFault("ACCESS_DENIED", "未授权发布者", effect="NO_EFFECT")
        return {
            "result": "opened",
            "provider_object_id": "registry",
            "actions": [Action.REGISTER.value],
            "grant": grant,
        }

    async def invoke(self, context: ProviderContext, action: str, args: dict) -> ProviderResult:
        """授权先于解码，效果只写入 Provider 元数据。"""
        spec = ROUTES.get(action)
        if spec is None:
            raise ProviderFault("NOT_SUPPORTED", "未知 Observer 动作", effect="NO_EFFECT")
        if self._scheme(context.scheme_id) != spec.scheme:
            raise ProviderFault("ACCESS_DENIED", "动作与方案不符", effect="NO_EFFECT")
        if spec.action == Action.REGISTER:
            publisher = self._publishers.get(context.principal)
            if (
                context.provider_object_id != "registry"
                or publisher is None
                or not context.caller_domain_id
                or not context.caller_domain_id.strip()
            ):
                raise ProviderFault("ACCESS_DENIED", "需要受信发布者", effect="NO_EFFECT")
            source = CallContext(publisher, context.caller_domain_id)
        else:
            if context.provider_object_id != "root" or context.principal != self._admin:
                raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
            source = CallContext()
        try:
            result = await dispatch(self._facade, spec, source, args, MAX_REQUEST_BODY_BYTES)
        except RegistryError as exc:
            raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
        except RegistryOutputError as exc:
            raise ProviderFault("INTERNAL_ERROR", str(exc), effect=exc.effect) from exc
        try:
            value = {k: v for k, v in asdict(result).items() if k != "effect" and v is not None}
            return ProviderResult(value, result.effect)
        except (TypeError, ValueError, OverflowError, RecursionError) as exc:
            raise ProviderFault(
                "INTERNAL_ERROR", "Observer 登记结果编码失败", effect=result.effect
            ) from exc
