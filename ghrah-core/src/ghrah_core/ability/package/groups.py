"""从捕获的定义生成 v0.2 发行版包组读面。"""

from collections import defaultdict
from collections.abc import Iterable

from .installed_store import version_sort_key
from .sources import PackageVersion

AGENT_CONTROL = frozenset({"conversation", "end_task"})


def grantable_operations(row: PackageVersion) -> list[str]:
    """按旧版口径排除未暴露成员和轮次控制成员。"""
    if row.definition is None:
        return []
    control = AGENT_CONTROL if row.full_name == "ghrah.core" else ()
    return sorted(
        key for key, op in row.definition.operations.items() if op.expose and key not in control
    )


def version_view(row: PackageVersion, latest: str | None) -> dict:
    """返回发行版范围的版本事实及完整包组字段。"""
    operations = sorted(row.definition.operations) if row.definition else []
    skills = sorted(row.definition.skills) if row.definition else []
    return {
        "version": row.version,
        "origin": row.origin,
        "ability_type": "kernel" if row.origin == "builtin" else "external",
        "lock_state": row.lock_state,
        "problem": row.problem,
        "shadowed_builtin": row.shadowed_builtin,
        "is_latest": row.version == latest,
        "operations": operations,
        "grantable_operations": grantable_operations(row),
        "skills": skills,
        "member_count": len(operations) + len(skills) if row.definition else None,
        "project": None,
        "agent": None,
    }


def package_groups(available: bool, rows: Iterable[PackageVersion]) -> dict:
    """保持发行版包组 wire，并按 SemVer 数值顺序投影外部版本。"""
    by_package: dict[str, list[PackageVersion]] = defaultdict(list)
    for row in rows:
        by_package[row.full_name].append(row)
    groups = []
    for full_name, versions in sorted(by_package.items()):
        versions.sort(key=lambda item: version_sort_key(item.version))
        latest = next(
            (row.version for row in reversed(versions) if row.origin == "installed"), None
        )
        views = [version_view(row, latest) for row in versions]
        preferred = next((row for row in reversed(views) if row["is_latest"]), views[-1])
        definition = next((row.definition for row in versions if row.definition), None)
        groups.append(
            {
                "namespace": versions[0].namespace,
                "name": versions[0].name,
                "full_name": full_name,
                "title": definition.title if definition else None,
                "ability_type": "kernel" if latest is None else "external",
                "versions": views,
                "latest_version": latest,
                "operations": preferred["operations"],
                "skills": preferred["skills"],
            }
        )
    return {
        "format": "ghrah.ability-control.package-groups.v1",
        "scope": "distribution",
        "installed_available": available,
        "project_id": None,
        "agent_id": None,
        "groups": groups,
    }
