"""能力目录与实例成员池的端口，隔离应用服务与旧装配实现。"""

from collections.abc import Callable
from typing import Any, Protocol

from ghrah.legacy.ability.records import ToolRef


class CatalogPort(Protocol):
    """目录分页、成员说明和重载所需的最小接口。"""

    def member_page(
        self, after: dict[str, str] | None, limit: int
    ) -> list[tuple[dict[str, str], str]]:
        """按游标返回成员引用与截断说明，以及用于探测下一页的额外一行。"""
        ...

    def template_candidate(self, ref: dict[str, str]) -> dict[str, Any] | None:
        """返回成员是否可作为模板候选及其展示条件。"""
        ...

    def groups(self) -> dict[str, Any]:
        """读取按包、版本和类型组织的目录说明。"""
        ...

    def member(self, ref: dict[str, str]) -> dict[str, Any]:
        """读取一个成员的完整契约与装配状态。"""
        ...

    def profile(self, package: str, version: str) -> dict[str, Any]:
        """读取一个版本的校验和与 MCP 快照。"""
        ...

    def reload(self, ref: dict[str, str] | None) -> tuple[bool, dict[str, Any] | None]:
        """重建目录并可按包版本返回重载后的状态。"""
        ...


class InstanceMembersPort(Protocol):
    """实例成员池的读取、版本解析与整表替换所需的最小接口。"""

    def snapshot(self, agent_id: str) -> list[dict[str, Any]]:
        """返回成员快照，每项包含限定成员名、版本、可用版本和排序后的别名列表 bindings。"""
        ...

    def state(self, ref: dict[str, str]) -> dict[str, bool] | None:
        """返回指定成员版本的 bindable 与 grantable 状态。"""
        ...

    def member(self, ref: dict[str, str]) -> dict[str, Any]:
        """读取指定成员版本的目录定义；缺失时抛出 CoreError。"""
        ...

    def problem(self, ref: dict[str, str]) -> str | None:
        """返回指定成员版本的装配问题；可绑定时为空。"""
        ...

    def permits_turn_completion(self, ref: ToolRef) -> bool:
        """核对是否允许此版本的成员使用轮次完成入口。"""
        ...

    def template_candidate(self, ref: dict[str, str]) -> dict[str, Any] | None:
        """返回成员能否作为模板候选及其展示条件。"""
        ...

    def replace(
        self, agent_id: str, members: list[dict[str, Any]], bound: list[dict[str, str]]
    ) -> bool:
        """以完整成员列表替换实例池，并返回是否发生变化。"""
        ...


class ToolExecutionPort(Protocol):
    """工具执行前复核、受管入口检查与宿主调用所需的最小接口。"""

    def require_run(self, run: Any) -> None:
        """核对运行实例仍存在且可执行。"""
        ...

    def binding_current(self, agent_id: str, tool: Any, *, managed: bool) -> bool:
        """核对冻结声明仍对应当前绑定与别名身份。"""
        ...

    def explain(self, agent_id: str, ref: Any) -> Any:
        """返回指定成员对 Agent 的当前授权决定。"""
        ...

    def managed_declarable(self, ref: Any) -> bool:
        """报告成员是否装配了可声明的受管定义或入口。"""
        ...

    def trusted_managed(self, ref: Any) -> bool:
        """报告成员是否由宿主装配了可信的受管入口。"""
        ...

    def transactional_action(self, ref: Any) -> bool:
        """报告成员是否属于须走专用结算入口的事务动作。"""
        ...

    def component_declares(self, ref: Any) -> bool:
        """报告成员是否由活动组件代次声明。"""
        ...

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
        ...

    def hosted_handler(self, ref: Any) -> Any:
        """返回受管宿主当前装配的处理器；未装配时为空。"""
        ...

    def hosted_current(self, ref: Any, handler: Any) -> bool:
        """核对受管宿主处理器在授权后未被重新装配。"""
        ...

    def raw_handler(self, ref: Any) -> Any:
        """返回旧包或宿主直接装配的处理器；未装配时为空。"""
        ...

    def require_bound_member(self, agent_id: str, ref: Any) -> None:
        """核对成员仍绑定且实现完整，缺失时抛出领域错误。"""
        ...


class AbilityAccessPort(Protocol):
    """授权、别名和宿主许可所需的目录读写入口。"""

    def agents(self) -> list[tuple[str, str]]:
        """只读取列表所需的身份和名称。"""
        ...

    def state(self, ref: ToolRef) -> dict | None:
        """读取精确版本的装配和可用性。"""
        ...

    def explain(self, agent_id: str, ref: ToolRef) -> dict:
        """返回授权决定和有效绑定。"""
        ...

    def grant(self, agent_id: str, ref: ToolRef) -> bool:
        """在原授权事务中授予成员。"""
        ...

    def revoke(self, agent_id: str, ref: ToolRef) -> bool:
        """在原授权事务中撤销成员与别名。"""
        ...

    def default_names(self, agent_id: str, ref: ToolRef) -> set[str]:
        """读取指定成员的默认别名。"""
        ...

    def bind(self, agent_id: str, name: str, ref: ToolRef) -> dict:
        """返回写入或复用的绑定身份。"""
        ...

    def unbind(self, agent_id: str, name: str) -> bool:
        """解除指定别名。"""
        ...

    def binding_snapshot(self, agent_id: str) -> dict:
        """读取版本和默认绑定列表。"""
        ...

    def replace_bindings(
        self, agent_id: str, expected_version: str, bindings: tuple[tuple[str, ToolRef], ...]
    ) -> tuple[dict, bool]:
        """保留目录对预期版本的检查和整批回滚。"""
        ...

    def configure_host(
        self, principal: str, contract: str, enabled: bool, effects_for: dict | None
    ) -> bool:
        """将许可写入已装配执行器使用的同一目录。"""
        ...
