"""Core Ability 应用服务的版本化管理动作。"""

from collections.abc import Callable
from inspect import signature

from ghrah.adapters.ability import (
    AbilityAccessAdapter,
    AbilityCatalogAdapter,
    AbilityMembersAdapter,
)
from ghrah.entity import ActionOutcome
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.service.ability import (
    AbilityAccessService,
    CatalogService,
    InstanceMembersService,
)
from ghrah_kernel.provider import ProviderResult

ACTIONS = (
    "catalog_list",
    "catalog_groups",
    "catalog_member",
    "catalog_profile",
    "catalog_reload",
    "ability_host_configure",
    "agent_list",
    "ability_inspect",
    "ability_grant",
    "ability_revoke",
    "ability_bind",
    "ability_unbind",
    "ability_bindings",
    "ability_bindings_replace",
    "ability_members_update",
)


class AbilityApi:
    """同一 Core 数据所有者提供的能力目录与 Agent 授权协议适配。"""

    def __init__(
        self,
        core: Core,
        library: AbilityLibrary,
        catalog: CatalogService | None = None,
        members: InstanceMembersService | None = None,
        access: AbilityAccessService | None = None,
    ) -> None:
        self.access = access or AbilityAccessService(AbilityAccessAdapter(core, library))
        self._catalog = catalog or CatalogService(
            AbilityCatalogAdapter(core.abilities.catalog, library)
        )
        self._members = members or InstanceMembersService(
            AbilityMembersAdapter(core.abilities, library)
        )
        self._handlers = {
            "catalog_list": self.catalog_list,
            "catalog_groups": self.catalog_groups,
            "catalog_member": self.catalog_member,
            "catalog_profile": self.catalog_profile,
            "catalog_reload": self.catalog_reload,
            "ability_host_configure": self.configure_host,
            "agent_list": self.agent_list,
            "ability_inspect": self.inspect,
            "ability_grant": self.grant,
            "ability_revoke": self.revoke,
            "ability_bind": self.bind,
            "ability_unbind": self.unbind,
            "ability_bindings": self.binding_snapshot,
            "ability_bindings_replace": self.replace_bindings,
            "ability_members_update": self.update_members,
        }

    @property
    def members(self) -> InstanceMembersService:
        """暴露返回中性结果信封的成员服务，供其他应用服务注入。"""
        return self._members

    def handlers(self) -> dict[str, Callable[..., ProviderResult]]:
        """按动作名返回绑定到实例的具体处理函数。"""
        return self._handlers.copy()

    def invoke(self, action: str, arguments: dict) -> ProviderResult:
        """核验动作和参数形状，再调用对应的领域服务。"""
        if action not in self._handlers or not isinstance(arguments, dict):
            raise CoreError("INVALID_ARGUMENT", "Ability 动作或参数无效")
        handler = self._handlers[action]
        try:
            signature(handler).bind(**arguments)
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

    def update_members(self, *, agent_id: str, members: list) -> ProviderResult:
        """兼容旧 Provider：以完整成员列表保存实例版本与绑定状态。"""
        return self._outcome_result(self._members.update_members(agent_id, members))

    def configure_host(
        self, *, principal: str, contract: str, enabled: bool, effects_for: dict | None
    ) -> ProviderResult:
        """修改受托宿主的运行许可，不替代 Agent 授权或单次执行申请。"""
        return self._outcome_result(
            self.access.configure_host(
                principal=principal, contract=contract, enabled=enabled, effects_for=effects_for
            )
        )

    def agent_list(self, *, cursor: str | None = None) -> ProviderResult:
        """读取用于授权和绑定界面的 Core Agent 身份。"""
        return self._outcome_result(self.access.agent_list(cursor=cursor))

    def inspect(self, *, agent_id: str, ref: dict) -> ProviderResult:
        """读取该 Agent 对指定成员的权限与工具名。"""
        return self._outcome_result(self.access.inspect(agent_id=agent_id, ref=ref))

    def set_member_bound(self, *, agent_id: str, ref: dict, bind: bool) -> ProviderResult:
        """按实例成员池语义切换单个成员的绑定即授权状态。"""
        return self._outcome_result(
            self._members.set_member_bound(agent_id=agent_id, ref=ref, bind=bind)
        )

    def grant(self, *, agent_id: str, ref: dict) -> ProviderResult:
        """持久化管理员授权。"""
        return self._outcome_result(self.access.grant(agent_id=agent_id, ref=ref))

    def revoke(self, *, agent_id: str, ref: dict) -> ProviderResult:
        """撤销授权及对应绑定。"""
        return self._outcome_result(self.access.revoke(agent_id=agent_id, ref=ref))

    def bind(self, *, agent_id: str, ref: dict, name: str) -> ProviderResult:
        """为授权成员绑定模型工具名。"""
        return self._outcome_result(self.access.bind(agent_id=agent_id, ref=ref, name=name))

    def unbind(self, *, agent_id: str, name: str) -> ProviderResult:
        """解除工具名绑定，保留授权。"""
        return self._outcome_result(self.access.unbind(agent_id=agent_id, name=name))

    def binding_snapshot(self, *, agent_id: str) -> ProviderResult:
        """读取 Agent 的默认工具配置和版本。"""
        return self._outcome_result(self.access.binding_snapshot(agent_id=agent_id))

    def replace_bindings(
        self, *, agent_id: str, expected_version: str, bindings: list
    ) -> ProviderResult:
        """原子更新默认工具配置，缺省别名取精确成员键。"""
        return self._outcome_result(
            self.access.replace_bindings(
                agent_id=agent_id, expected_version=expected_version, bindings=bindings
            )
        )
