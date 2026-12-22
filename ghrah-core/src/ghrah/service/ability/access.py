"""管理 Agent 对具体能力成员的授权、默认工具以及受托宿主许可。"""

import re
from dataclasses import asdict

from ghrah.entity import ActionOutcome
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier
from ghrah.ports.ability import AbilityAccessPort

PAGE_SIZE = 20


def _ref(value: dict) -> ToolRef:
    if not isinstance(value, dict) or value.keys() != {"package", "version", "member"}:
        raise CoreError("INVALID_ARGUMENT", "能力成员必须包含包、版本与成员标识")
    return ToolRef(**value)


def _result(value: dict, changed: bool = False) -> ActionOutcome:
    return ActionOutcome(value, "EFFECT_OCCURRED" if changed else "NO_EFFECT")


class AbilityAccessService:
    """组合目录状态与授权决定，只通过端口提交变更。"""

    def __init__(self, access: AbilityAccessPort) -> None:
        self._access = access

    def configure_host(
        self, *, principal: str, contract: str, enabled: bool, effects_for: dict | None
    ) -> ActionOutcome:
        """修改受托宿主的运行许可，不替代 Agent 授权或单次执行申请。"""
        changed = self._access.configure_host(principal, contract, enabled, effects_for)
        return _result({"enabled": enabled}, changed)

    def agent_list(self, *, cursor: str | None = None) -> ActionOutcome:
        """读取用于授权和绑定界面的 Core Agent 身份。"""
        if cursor is not None:
            identifier(cursor, "Agent 游标")
        rows = sorted(
            (agent_id, name)
            for agent_id, name in self._access.agents()
            if cursor is None or agent_id > cursor
        )[: PAGE_SIZE + 1]
        return _result(
            {
                "items": [
                    {"agent_id": agent_id, "name": name} for agent_id, name in rows[:PAGE_SIZE]
                ],
                "next_cursor": rows[PAGE_SIZE - 1][0] if len(rows) > PAGE_SIZE else None,
            }
        )

    def inspect(self, *, agent_id: str, ref: dict) -> ActionOutcome:
        """读取该 Agent 对指定成员的权限与工具名。"""
        access, tool = self._access, _ref(ref)
        identifier(agent_id, "Agent 标识")
        state = self._access.state(tool)
        decision = access.explain(agent_id, tool)
        return _result(
            {
                **(state or {}),
                **decision,
                "ref": asdict(tool),
                "grantable": state is not None and state["grantable"],
                "discoverable": decision["allowed"] and state is not None and state["grantable"],
                "bindable": state is not None and state["bindable"],
            }
        )

    def grant(self, *, agent_id: str, ref: dict) -> ActionOutcome:
        """持久化管理员授权。"""
        identifier(agent_id, "Agent 标识")
        tool = _ref(ref)
        state = self._access.state(tool)
        if state is None or not state["grantable"]:
            raise CoreError("TOOL_UNAVAILABLE", "能力成员尚未装配")
        return _result({"allowed": True}, self._access.grant(agent_id, tool))

    def revoke(self, *, agent_id: str, ref: dict) -> ActionOutcome:
        """撤销授权及对应绑定。"""
        identifier(agent_id, "Agent 标识")
        return _result({"allowed": False}, self._access.revoke(agent_id, _ref(ref)))

    def bind(self, *, agent_id: str, ref: dict, name: str) -> ActionOutcome:
        """为授权成员绑定模型工具名。"""
        access, tool = self._access, _ref(ref)
        identifier(agent_id, "Agent 标识")
        state = self._access.state(tool)
        if state is None or not state["bindable"]:
            raise CoreError("TOOL_UNAVAILABLE", "能力成员没有可绑定的执行器")
        existing = access.default_names(agent_id, tool)
        return _result(access.bind(agent_id, name, tool), name not in existing)

    def unbind(self, *, agent_id: str, name: str) -> ActionOutcome:
        """解除工具名绑定，保留授权。"""
        identifier(agent_id, "Agent 标识")
        identifier(name, "工具绑定名")
        changed = self._access.unbind(agent_id, name)
        return _result({"unbound": changed}, changed)

    def binding_snapshot(self, *, agent_id: str) -> ActionOutcome:
        """读取 Agent 的默认工具配置和版本。"""
        identifier(agent_id, "Agent 标识")
        return _result(self._access.binding_snapshot(agent_id))

    def replace_bindings(
        self, *, agent_id: str, expected_version: str, bindings: list
    ) -> ActionOutcome:
        """原子更新默认工具配置，缺省别名取精确成员键。"""
        identifier(agent_id, "Agent 标识")
        if not isinstance(expected_version, str) or not re.fullmatch(
            r"[a-f0-9]{64}", expected_version
        ):
            raise CoreError("INVALID_ARGUMENT", "默认工具配置版本无效")
        if not isinstance(bindings, list):
            raise CoreError("INVALID_ARGUMENT", "默认工具绑定列表无效")
        desired = []
        for item in bindings:
            if not isinstance(item, dict) or item.keys() not in ({"ref"}, {"ref", "name"}):
                raise CoreError("INVALID_ARGUMENT", "默认绑定必须包含精确成员和可选工具名")
            ref = _ref(item["ref"])
            desired.append((item.get("name", ref.member), ref))
        result, changed = self._access.replace_bindings(agent_id, expected_version, tuple(desired))
        return _result(result, changed)
