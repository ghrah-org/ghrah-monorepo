"""把 Core 运行态的工具授权、宿主与组件入口适配为工具执行端口。"""

import sqlite3
from collections.abc import Callable
from typing import Any

from ghrah.legacy.ability.member_bindings import bound_member_ref, member_label
from ghrah.legacy.agents.service.directory import require_run
from ghrah.legacy.errors import CoreError


class AbilityToolExecutionAdapter:
    """连接工具执行服务与 Core 的实例授权及运行态处理器装配。"""

    def __init__(self, db: sqlite3.Connection, access: Any) -> None:
        """持有 Core 数据库连接与 AbilityAccess 运行态。"""
        self._db = db
        self._access = access

    def require_run(self, run: Any) -> None:
        """核对运行实例仍存在且可执行。"""
        require_run(self._db, run)

    def binding_current(self, agent_id: str, tool: Any, *, managed: bool) -> bool:
        """核对冻结声明仍对应当前绑定与别名身份。"""
        return bool(self._access.binding_current(agent_id, tool, managed=managed))

    def explain(self, agent_id: str, ref: Any) -> Any:
        """返回指定成员对 Agent 的当前授权决定。"""
        return self._access.explain(agent_id, ref)

    def managed_declarable(self, ref: Any) -> bool:
        """报告成员是否装配了可声明的受管定义或入口。"""
        return bool(self._access.managed_declarable(ref))

    def trusted_managed(self, ref: Any) -> bool:
        """报告成员是否由宿主装配了可信的受管入口。"""
        return bool(self._access.trusted_managed(ref))

    def transactional_action(self, ref: Any) -> bool:
        """报告成员是否属于须走专用结算入口的事务动作。"""
        return ref in self._access._actions

    def component_declares(self, ref: Any) -> bool:
        """报告成员是否由活动组件代次声明。"""
        return bool(self._access.component_tools.declares(ref))

    async def execute_component(
        self,
        ref: Any,
        address: Any,
        arguments: dict[str, Any],
        *,
        approval: Any,
        authorize: Callable[[], None],
    ) -> Any:
        """通过受管组件运行时执行工具。"""
        return await self._access.component_tools.execute(
            ref, address, arguments, approval=approval, authorize=authorize
        )

    def hosted_handler(self, ref: Any) -> Any:
        """返回受管宿主当前装配的处理器；未装配时为空。"""
        return self._access._hosted.get(ref)

    def hosted_current(self, ref: Any, handler: Any) -> bool:
        """核对受管宿主处理器在授权后未被重新装配。"""
        return self._access._hosted.get(ref) is handler

    def raw_handler(self, ref: Any) -> Any:
        """返回旧包或宿主直接装配的处理器；未装配时为空。"""
        access = self._access
        if access.conversation_available(ref) or access.component_tools.declares(ref):
            return None
        return access._package_handlers.get(ref) or access._handlers.get(ref)

    def require_bound_member(self, agent_id: str, ref: Any) -> None:
        """核对成员仍绑定且实现完整，缺失时抛出领域错误。"""
        access = self._access
        for entry in access._bound_entries(agent_id):
            if bound_member_ref(entry) == ref:
                problem = access.member_problem(ref)
                if problem is not None:
                    raise CoreError(
                        "BOUND_MEMBER_MISSING",
                        f"绑定的能力成员缺失：{member_label(entry)}（{problem}）",
                    )
