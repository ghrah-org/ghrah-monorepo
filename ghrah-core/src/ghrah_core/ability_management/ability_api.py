"""Core Ability 应用服务的版本化管理动作。"""

import re
from dataclasses import asdict
from inspect import signature

from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import MAX_MODEL_TOOLS, ToolRef
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah.validation import identifier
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
)

PAGE_SIZE = 20


def _ref(value: dict) -> ToolRef:
    if not isinstance(value, dict) or value.keys() != {"package", "version", "member"}:
        raise CoreError("INVALID_ARGUMENT", "能力成员必须包含包、版本与成员标识")
    return ToolRef(**value)


def _result(value: dict, changed: bool = False) -> ProviderResult:
    return ProviderResult(value, "EFFECT_OCCURRED" if changed else "NO_EFFECT")


class AbilityApi:
    """同一 Core 数据所有者提供的能力目录与 Agent 授权操作。"""

    def __init__(self, core: Core, library: AbilityLibrary) -> None:
        self._core = core
        self._library = library
        handlers = {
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
        }
        self._handlers = {name: (handler, signature(handler)) for name, handler in handlers.items()}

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

    def catalog_list(self, *, cursor: dict | None = None) -> ProviderResult:
        """分页提供模板可选择的能力成员和宿主条件。"""
        after = _ref(cursor) if cursor is not None else None
        access = self._core.abilities
        rows = access.catalog.member_page(after, PAGE_SIZE + 1)
        members = []
        for ref, description in rows[:PAGE_SIZE]:
            if (candidate := self._library.template_candidate(ref)) is not None:
                members.append(
                    {
                        **asdict(ref),
                        "description": description[:320],
                        **candidate,
                    }
                )
        return _result(
            {
                "items": members,
                "next_cursor": asdict(rows[PAGE_SIZE - 1][0]) if len(rows) > PAGE_SIZE else None,
            }
        )

    def catalog_groups(self) -> ProviderResult:
        """读取按 v0.2 wire 分组的版本、Operation 和 Skill。"""
        return _result(self._library.groups())

    def configure_host(
        self, *, principal: str, contract: str, enabled: bool, effects_for: dict | None
    ) -> ProviderResult:
        """修改受托宿主的运行许可，不替代 Agent 授权或单次执行申请。"""
        changed = self._core.abilities.registry.configure_host(
            principal, contract, enabled, effects_for
        )
        return _result({"enabled": enabled}, changed)

    def catalog_member(self, *, ref: dict) -> ProviderResult:
        """读取单个成员的完整契约和装配状态。"""
        return _result(self._library.member(_ref(ref)))

    def catalog_profile(self, *, package: str, version: str) -> ProviderResult:
        """读取版本的校验和 MCP 快照读面。"""
        ref = ToolRef(package, version, "profile")
        return _result(self._library.profile(ref.package, ref.version))

    def catalog_reload(
        self, *, package: str | None = None, version: str | None = None
    ) -> ProviderResult:
        """重新装配实际安装目录。"""
        if (package is None) != (version is None):
            raise CoreError("INVALID_ARGUMENT", "校验单个版本时需同时指定包和版本")
        ref = ToolRef(package, version, "profile") if package is not None else None
        changed = self._library.reload(refresh_connections=True)
        result = {"reloaded": True}
        if ref is not None:
            try:
                profile = self._library.profile(ref.package, ref.version)
            except CoreError as exc:
                if exc.code != "NOT_FOUND":
                    raise
                profile = {"problem": "NOT_FOUND", "verify": None}
            result.update(
                package=ref.package,
                version=ref.version,
                problem=profile["problem"],
                package_digest=(profile["verify"] or {}).get("package_digest"),
            )
        return _result(result, changed)

    def agent_list(self, *, cursor: str | None = None) -> ProviderResult:
        """读取用于授权和绑定界面的 Core Agent 身份。"""
        if cursor is not None:
            identifier(cursor, "Agent 游标")
        rows = sorted(
            (
                agent
                for agent in self._core.agents.list()
                if cursor is None or agent.agent_id > cursor
            ),
            key=lambda agent: agent.agent_id,
        )[: PAGE_SIZE + 1]
        return _result(
            {
                "items": [
                    {"agent_id": agent.agent_id, "name": agent.name} for agent in rows[:PAGE_SIZE]
                ],
                "next_cursor": rows[PAGE_SIZE - 1].agent_id if len(rows) > PAGE_SIZE else None,
            }
        )

    def inspect(self, *, agent_id: str, ref: dict) -> ProviderResult:
        """读取该 Agent 对指定成员的权限与工具名。"""
        access, tool = self._core.abilities, _ref(ref)
        identifier(agent_id, "Agent 标识")
        state = self._library.state(tool)
        decision = access.explain(agent_id, tool)
        return _result(
            {
                **(asdict(state) if state is not None else {}),
                **asdict(decision),
                "ref": asdict(tool),
                "bindings": list(access.bindings(agent_id, tool)),
                "grantable": state is not None and state.grantable,
                "discoverable": decision.allowed and state is not None and state.grantable,
                "bindable": state is not None and state.bindable,
            }
        )

    def grant(self, *, agent_id: str, ref: dict) -> ProviderResult:
        """持久化管理员授权。"""
        identifier(agent_id, "Agent 标识")
        tool = _ref(ref)
        state = self._library.state(tool)
        if state is None or not state.grantable:
            raise CoreError("TOOL_UNAVAILABLE", "能力成员尚未装配")
        return _result({"allowed": True}, self._core.abilities.grant(agent_id, tool))

    def revoke(self, *, agent_id: str, ref: dict) -> ProviderResult:
        """撤销授权及对应绑定。"""
        identifier(agent_id, "Agent 标识")
        return _result({"allowed": False}, self._core.abilities.revoke(agent_id, _ref(ref)))

    def bind(self, *, agent_id: str, ref: dict, name: str) -> ProviderResult:
        """为授权成员绑定模型工具名。"""
        access, tool = self._core.abilities, _ref(ref)
        identifier(agent_id, "Agent 标识")
        state = self._library.state(tool)
        if state is None or not state.bindable:
            raise CoreError("TOOL_UNAVAILABLE", "能力成员没有可绑定的执行器")
        existing = {
            binding.name
            for binding in access.authorized_tools(agent_id, defaults_only=True)
            if binding.ref == tool
        }
        bound = access.bind(agent_id, name, tool)
        return _result({"binding_id": bound.binding_id, "name": bound.name}, name not in existing)

    def unbind(self, *, agent_id: str, name: str) -> ProviderResult:
        """解除工具名绑定，保留授权。"""
        identifier(agent_id, "Agent 标识")
        identifier(name, "工具绑定名")
        changed = self._core.abilities.unbind(agent_id, name)
        return _result({"unbound": changed}, changed)

    def binding_snapshot(self, *, agent_id: str) -> ProviderResult:
        """读取 Agent 的默认工具配置和版本。"""
        identifier(agent_id, "Agent 标识")
        return _result(self._core.abilities.binding_snapshot(agent_id))

    def replace_bindings(
        self, *, agent_id: str, expected_version: str, bindings: list
    ) -> ProviderResult:
        """原子更新默认工具配置，缺省别名取精确成员键。"""
        identifier(agent_id, "Agent 标识")
        if not isinstance(expected_version, str) or not re.fullmatch(
            r"[a-f0-9]{64}", expected_version
        ):
            raise CoreError("INVALID_ARGUMENT", "默认工具配置版本无效")
        if not isinstance(bindings, list) or len(bindings) > MAX_MODEL_TOOLS:
            raise CoreError("INVALID_ARGUMENT", "默认工具绑定列表无效")
        desired = []
        for item in bindings:
            if not isinstance(item, dict) or item.keys() not in ({"ref"}, {"ref", "name"}):
                raise CoreError("INVALID_ARGUMENT", "默认绑定必须包含精确成员和可选工具名")
            ref = _ref(item["ref"])
            desired.append((item.get("name", ref.member), ref))
        result, changed = self._core.abilities.replace_bindings(
            agent_id, expected_version, tuple(desired)
        )
        return _result(result, changed)
