"""Core Provider 的动作路由表：每个协议动作对应一个明确入口。"""

import sqlite3
from collections.abc import Awaitable, Callable
from inspect import isawaitable, signature
from typing import Any

from ghrah.errors import CoreError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.provider import ProviderFault, ProviderResult

from ghrah_core.ability_management.ability_import import IMPORT_ACTIONS
from ghrah_core.agent_management import ACTIONS as MANAGEMENT_ACTIONS
from ghrah_core.agent_management import CONTROL
from ghrah_core.executor_registry import ACTION as REGISTER_EXECUTOR
from ghrah_core.executor_registry import EXECUTOR_CONTROL
from ghrah_core.message_management import ACTIONS as MESSAGE_ACTIONS

from . import room_model_assets
from .project_agents import ACTIONS as PROJECT_AGENT_ACTIONS
from .room_messages import ACTIONS as ROOM_ACTIONS

ActionHandler = Callable[[ProviderContext, dict], ProviderResult | Awaitable[ProviderResult]]


class CoreActions:
    """集中登记协议动作到处理函数的映射，不按动作组猜测归属。"""

    def __init__(
        self,
        *,
        caller: Any,
        abilities: Any,
        messages: Any,
        room_messages: Any,
        assets: Any,
        agents: Any,
        agent_provider: Any,
        admissions: Any,
        registry: Any,
        identities: Any,
        config: dict,
        service: str,
        publish_action: str,
        subject_principal: str,
        writes: dict[str, str],
    ) -> None:
        self._caller = caller
        self._config = config
        self._service = service
        self._identities = identities
        self._subject = subject_principal
        self._writes = writes
        self._abilities = abilities
        self._registry = registry
        self._agent_provider = agent_provider
        self._messages = messages
        self._room_messages = room_messages
        self._assets = assets
        self._agents = agents

        routes: dict[str, ActionHandler] = {
            # AbilityApi 的每个动作直接绑定到该动作的方法。
            **{action: self._api(handler) for action, handler in abilities.api.handlers().items()},
            **{action: self._import_action(action) for action in IMPORT_ACTIONS},
            REGISTER_EXECUTOR: self._register_executor,
            **{action: self._executor_lifecycle(action) for action in EXECUTOR_CONTROL},
            **{action: self._message_action(action) for action in MESSAGE_ACTIONS},
            **{action: self._room_action(action) for action in ROOM_ACTIONS},
            room_model_assets.ACTION: self._room_attachment,
            publish_action: self._publish,
            **{action: self._managed_agent(action) for action in MANAGEMENT_ACTIONS},
            **{
                action: self._control_action(
                    admissions.admit if action == "admit" else admissions.withdraw
                )
                for action in CONTROL
            },
            **{action: self._project_agent(action) for action in PROJECT_AGENT_ACTIONS},
        }
        self.routes: dict[str, ActionHandler] = routes

    @staticmethod
    def _api(handler: Callable[..., ProviderResult]) -> ActionHandler:
        parameters = signature(handler)

        def route(context: ProviderContext, arguments: dict) -> ProviderResult:
            if not isinstance(arguments, dict):
                raise CoreError("INVALID_ARGUMENT", "Ability 动作或参数无效")
            try:
                parameters.bind(**arguments)
            except TypeError as exc:
                raise CoreError("INVALID_ARGUMENT", "Ability 动作的参数不完整或多余") from exc
            return handler(**arguments)

        return route

    def _import_action(self, action: str) -> ActionHandler:
        async def route(context: ProviderContext, arguments: dict) -> ProviderResult:
            owner = context.caller_domain_id or context.session_id
            return await self._abilities.import_action(owner, action, arguments)

        return route

    async def _register_executor(self, context: ProviderContext, arguments: dict) -> ProviderResult:
        changed = await self._registry.register(context, arguments)
        return ProviderResult({"changed": changed}, "NO_EFFECT")

    def _executor_lifecycle(self, action: str) -> ActionHandler:
        def route(context: ProviderContext, arguments: dict) -> ProviderResult:
            if context.principal != self._config["administrator"]:
                raise CoreError("ACCESS_DENIED", "需要系统管理权限")
            changed = self._registry.lifecycle(action, arguments)
            return ProviderResult({"changed": changed}, "NO_EFFECT")

        return route

    def _message_action(self, action: str) -> ActionHandler:
        return lambda context, arguments: self._messages.invoke(
            context.principal, action, arguments
        )

    def _room_action(self, action: str) -> ActionHandler:
        return lambda context, arguments: self._room_messages.invoke(action, arguments)

    async def _room_attachment(self, context: ProviderContext, arguments: dict) -> ProviderResult:
        return await self._assets.read(context.caller_domain_id, arguments)

    async def _publish(self, context: ProviderContext, arguments: dict) -> ProviderResult:
        if context.principal != self._config["administrator"]:
            raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
        return await self._abilities.publish(self._caller, arguments)

    def _managed_agent(self, action: str) -> ActionHandler:
        async def route(context: ProviderContext, arguments: dict) -> ProviderResult:
            grant = self._identities.grant(context.principal, "system", self._service)
            permissions = set(grant["allowed_actions"])
            if context.principal == self._subject:
                permissions.update(
                    mapped for key, mapped in self._writes.items() if key in permissions
                )
            return await self._agent_provider.invoke(
                context.principal, action, arguments, permissions=permissions
            )

        return route

    def _control_action(self, handler: Callable[..., Awaitable[ProviderResult]]) -> ActionHandler:
        async def route(context: ProviderContext, arguments: dict) -> ProviderResult:
            if context.principal != self._config["administrator"]:
                raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
            return await handler(arguments)

        return route

    def _project_agent(self, action: str) -> ActionHandler:
        return lambda _context, arguments: self._agents.invoke(action, arguments)

    async def invoke(
        self, context: ProviderContext, action: str, arguments: dict
    ) -> ProviderResult:
        """按显式路由调用唯一处理函数并统一转换领域错误。"""
        route = self.routes.get(action)
        if route is None:
            raise ProviderFault("NOT_SUPPORTED", "不支持的 Core 动作", effect="NO_EFFECT")
        try:
            result = route(context, arguments)
            return await result if isawaitable(result) else result
        except CoreError as exc:
            raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
        except sqlite3.Error as exc:
            raise ProviderFault("STORAGE_UNAVAILABLE", "能力数据暂不可用") from exc
