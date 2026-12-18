"""把 Core 目录与 AbilityLibrary 翻译为能力目录端口所需的普通字典。"""

from dataclasses import asdict
from typing import Any

from ghrah_core.legacy.ability.package.library import AbilityLibrary
from ghrah_core.legacy.ability.records import ToolRef
from ghrah_core.legacy.errors import CoreError


class AbilityCatalogAdapter:
    """连接目录索引与能力包的组合读面，不承载分页或展示策略。"""

    def __init__(self, index: Any, library: AbilityLibrary) -> None:
        """持有只读目录索引与已装配的能力库。"""
        self._index = index
        self._library = library

    def member_page(
        self, after: dict[str, str] | None, limit: int
    ) -> list[tuple[dict[str, str], str]]:
        """把引用对象转换为目录服务可消费的字典引用。"""
        cursor = ToolRef(**after) if after is not None else None
        return [
            (asdict(ref), description)
            for ref, description in self._index.member_page(cursor, limit)
        ]

    def template_candidate(self, ref: dict[str, str]) -> dict[str, Any] | None:
        """查询一个成员是否能作为模板候选。"""
        candidate = self._library.template_candidate(ToolRef(**ref))
        return dict(candidate) if candidate is not None else None

    def groups(self) -> dict[str, Any]:
        """读取能力库的目录分组。"""
        return self._library.groups()

    def member(self, ref: dict[str, str]) -> dict[str, Any]:
        """读取单个成员的运行态说明。"""
        return self._library.member(ToolRef(**ref))

    def profile(self, package: str, version: str) -> dict[str, Any]:
        """读取一个包版本的校验与 MCP 快照。"""
        return self._library.profile(package, version)

    def reload(self, ref: dict[str, str] | None) -> tuple[bool, dict[str, Any] | None]:
        """重建能力库，并把单版本缺失统一成可表达的目录状态。"""
        changed = self._library.reload(refresh_connections=True)
        if ref is None:
            return changed, None
        try:
            profile = self._library.profile(ref["package"], ref["version"])
        except CoreError as exc:
            if exc.code != "NOT_FOUND":
                raise
            profile = {"problem": "NOT_FOUND", "verify": None}
        return changed, profile
