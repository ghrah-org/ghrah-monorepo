"""能力目录与实例成员池的端口，隔离应用服务与旧装配实现。"""

from typing import Any, Protocol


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
        """返回归一化后的成员池快照，每项含包名、限定成员名、版本和可用版本。"""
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

    def bindings(self, agent_id: str, ref: dict[str, str]) -> list[Any]:
        """返回指定成员当前的工具别名绑定。"""
        ...

    def template_candidate(self, ref: dict[str, str]) -> dict[str, Any] | None:
        """返回成员能否作为模板候选及其展示条件。"""
        ...

    def replace(
        self, agent_id: str, members: list[dict[str, Any]], bound: list[dict[str, str]]
    ) -> bool:
        """以完整成员列表替换实例池，并返回是否发生变化。"""
        ...
