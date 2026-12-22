"""Core Ability 旧 Provider 门面：只保留协议适配与领域服务转调。"""

from collections.abc import Callable
from inspect import signature

from ghrah.adapters.ability import (
    AbilityCatalogAdapter,
    AbilityMembersAdapter,
)
from ghrah.entity import ActionOutcome
from ghrah.entity.ability import CATALOG_ACTIONS
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.service.ability import (
    CatalogService,
    InstanceMembersService,
)
from ghrah_kernel.provider import ProviderResult

ACTIONS = (*CATALOG_ACTIONS, "agent_ability_update_members")


class AbilityApi:
    """同一 Core 数据所有者提供的能力目录与 Agent 授权协议适配。"""

    def __init__(
        self,
        core: Core,
        library: AbilityLibrary,
        catalog: CatalogService | None = None,
        members: InstanceMembersService | None = None,
    ) -> None:
        self._catalog = catalog or CatalogService(
            AbilityCatalogAdapter(core.abilities.catalog, library)
        )
        self._members = members or InstanceMembersService(
            AbilityMembersAdapter(core.abilities, library)
        )
        handlers = {
            "catalog_list": self.catalog_list,
            "catalog_groups": self.catalog_groups,
            "catalog_member": self.catalog_member,
            "catalog_profile": self.catalog_profile,
            "catalog_reload": self.catalog_reload,
            "agent_ability_update_members": self.agent_ability_update_members,
        }
        self._handlers = {name: (handler, signature(handler)) for name, handler in handlers.items()}

    @property
    def members(self) -> InstanceMembersService:
        """暴露返回中性结果信封的成员服务，供其他应用服务注入。"""
        return self._members

    def handlers(self) -> dict[str, Callable[..., ProviderResult]]:
        """按动作名返回绑定到实例的具体处理函数。"""
        return {name: handler for name, (handler, _parameters) in self._handlers.items()}

    def invoke(self, action: str, arguments: dict) -> ProviderResult:
        """核验动作和参数形状，再调用对应的领域服务。"""
        if action not in self._handlers or not isinstance(arguments, dict):
            raise CoreError("INVALID_ARGUMENT", "Ability 动作或参数无效")
        handler, parameters = self._handlers[action]
        try:
            parameters.bind(**arguments)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "Ability 动作的参数不完整或多余") from exc
        return handler(**arguments)

    def _outcome_result(self, outcome: ActionOutcome) -> ProviderResult:
        """把应用服务的结果信封转换为旧 Provider 结果。"""
        return ProviderResult(outcome.value, outcome.effect)

    def catalog_list(self, *, cursor: dict | None = None) -> ProviderResult:
        """兼容旧 Provider：转调目录服务。"""
        return self._outcome_result(self._catalog.catalog_list(cursor=cursor))

    def catalog_groups(self) -> ProviderResult:
        """兼容旧 Provider：转调目录服务。"""
        return self._outcome_result(self._catalog.catalog_groups())

    def catalog_member(self, *, ref: dict) -> ProviderResult:
        """兼容旧 Provider：转调目录服务。"""
        return self._outcome_result(self._catalog.catalog_member(ref=ref))

    def catalog_profile(self, *, package: str, version: str) -> ProviderResult:
        """兼容旧 Provider：转调目录服务。"""
        return self._outcome_result(self._catalog.catalog_profile(package=package, version=version))

    def catalog_reload(
        self, *, package: str | None = None, version: str | None = None
    ) -> ProviderResult:
        """兼容旧 Provider：转调目录服务。"""
        return self._outcome_result(self._catalog.catalog_reload(package=package, version=version))

    def list_instance_members(self, *, agent_id: str) -> ProviderResult:
        """兼容旧调用方：列出实例成员池的可见、绑定与可用状态。"""
        return self._outcome_result(self._members.list_members(agent_id))

    def agent_ability_update_members(self, *, agent_id: str, members: list) -> ProviderResult:
        """兼容旧 Provider：以完整成员列表保存实例版本与绑定状态。"""
        return self._outcome_result(self._members.update_members(agent_id, members))
