"""能力目录的持久化与运行态端口，隔离 Application Service 与旧装配实现。"""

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
