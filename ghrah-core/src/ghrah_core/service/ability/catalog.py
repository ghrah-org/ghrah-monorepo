"""能力目录应用服务：分页、条件展示与重载后的稳定结果。"""

from typing import Any

from ghrah_core.entity import ActionOutcome
from ghrah_core.legacy.errors import CoreError
from ghrah_core.ports.ability import CatalogPort

PAGE_SIZE = 20


def _ref(value: dict[str, Any]) -> dict[str, str]:
    """校验成员引用只含包、版本和成员三个字符串标识。"""
    if not isinstance(value, dict) or value.keys() != {"package", "version", "member"}:
        raise CoreError("INVALID_ARGUMENT", "能力成员必须包含包、版本与成员标识")
    if not all(isinstance(value[key], str) for key in ("package", "version", "member")):
        raise CoreError("INVALID_ARGUMENT", "能力成员必须包含包、版本与成员标识")
    return {key: value[key] for key in ("package", "version", "member")}


def _outcome(value: dict[str, Any], changed: bool = False) -> ActionOutcome:
    """把写操作标记转换为路由层可传递的效果信封。"""
    return ActionOutcome(value, "EFFECT_OCCURRED" if changed else "NO_EFFECT")


class CatalogService:
    """能力目录的查询与重载规则；不直接接触数据库、Kernel 或库对象。"""

    def __init__(self, catalog: CatalogPort) -> None:
        """注入目录端口。"""
        self._catalog = catalog

    def catalog_list(self, *, cursor: dict[str, Any] | None = None) -> ActionOutcome:
        """分页提供模板可选择的能力成员和宿主条件。"""
        after = _ref(cursor) if cursor is not None else None
        rows = self._catalog.member_page(after, PAGE_SIZE + 1)
        members = []
        for ref, description in rows[:PAGE_SIZE]:
            if (candidate := self._catalog.template_candidate(ref)) is not None:
                members.append(
                    {
                        **ref,
                        "description": description[:320],
                        **candidate,
                    }
                )
        return _outcome(
            {
                "items": members,
                "next_cursor": dict(rows[PAGE_SIZE - 1][0]) if len(rows) > PAGE_SIZE else None,
            }
        )

    def catalog_groups(self) -> ActionOutcome:
        """读取按 v0.2 wire 分组的版本、Operation 和 Skill。"""
        return _outcome(self._catalog.groups())

    def catalog_member(self, *, ref: dict[str, Any]) -> ActionOutcome:
        """读取单个成员的完整契约和装配状态。"""
        return _outcome(self._catalog.member(_ref(ref)))

    def catalog_profile(self, *, package: str, version: str) -> ActionOutcome:
        """读取版本的校验和 MCP 快照读面。"""
        return _outcome(self._catalog.profile(package, version))

    def catalog_reload(
        self, *, package: str | None = None, version: str | None = None
    ) -> ActionOutcome:
        """重新装配实际安装目录，并在指定包版本时返回重载结果。"""
        if (package is None) != (version is None):
            raise CoreError("INVALID_ARGUMENT", "校验单个版本时需同时指定包和版本")
        ref = (
            {"package": package, "version": version, "member": "profile"}
            if package is not None
            else None
        )
        changed, profile = self._catalog.reload(ref)
        result: dict[str, Any] = {"reloaded": True}
        if ref is not None and profile is not None:
            result.update(
                package=ref["package"],
                version=ref["version"],
                problem=profile["problem"],
                package_digest=(profile["verify"] or {}).get("package_digest"),
            )
        return _outcome(result, changed)
