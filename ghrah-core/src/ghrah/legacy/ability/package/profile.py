"""能力版本的校验、内容索引与 MCP 快照读面。"""

from ghrah.legacy.ability.package.digest import (
    collect_files,
    file_digest,
    tree_digest,
)
from ghrah.legacy.ability.package.groups import conversation_member
from ghrah.legacy.ability.package.installed_store import (
    InstalledStore,
    is_link,
)
from ghrah.legacy.ability.package.sources import PackageVersion

FILE_PREVIEW = 12
MEMBER_PREVIEW = 20


def profile(row: PackageVersion) -> dict:
    """报告 Core 已读取的版本和当前文件校验事实。"""
    expected = row.files
    mcp = None
    digest = row.digest
    present = row.root is not None and not is_link(row.root) and row.root.is_dir()
    if row.origin == "installed":
        assert row.root is not None
        entry = InstalledStore(row.root.parents[2]).resolve(row.full_name, row.version)
        present = entry is not None
        lock = entry.lock if entry else None
        expected = lock.files if lock else None
        digest = lock.package_digest if lock else None
        if row.definition and row.definition.origin == "mcp":
            health = lock.mcp if lock else None
            mcp = {
                "server": row.definition.mcp["server"],
                "fetched_at": health.fetched_at if health else None,
                "stale": health.stale if health else None,
                "has_error": bool(health and health.last_error),
            }
    try:
        if row.origin == "component":
            actual = (
                {name: file_digest(row.root / name) for name in (expected or {})}
                if row.root is not None
                else None
            )
        else:
            actual = collect_files(row.root) if present else {}
    except OSError, ValueError:
        actual = None
    problem = row.problem
    if problem is None and row.digest and digest is not None and row.digest != digest:
        problem = "definition_changed"
    verify = None
    if expected is not None and actual is not None:
        added = actual.keys() - expected.keys()
        removed = expected.keys() - actual.keys()
        changed = {key for key in actual.keys() & expected.keys() if actual[key] != expected[key]}
        ok = not (added or removed or changed or problem)
        verify = {
            "ok": ok,
            "code": problem or ("ok" if ok else "lock_digest_mismatch"),
            "package_digest": digest,
            "actual_digest": tree_digest(actual),
            "added": sorted(added)[:FILE_PREVIEW],
            "removed": sorted(removed)[:FILE_PREVIEW],
            "changed": sorted(changed)[:FILE_PREVIEW],
            "truncated": any(len(items) > FILE_PREVIEW for items in (added, removed, changed)),
        }
    return {
        "package": row.full_name,
        "version": row.version,
        "origin": row.origin,
        "problem": problem,
        "lock_state": row.lock_state,
        "shadowed_builtin": False,
        "members": [
            {
                "key": key,
                "type": "operation",
                "member_source": "mcp" if operation.mcp is not None else row.origin,
                "title": operation.title[:80],
                "description": operation.description[:120],
                "mcp": operation.mcp is not None,
                "expose": operation.expose,
                "conversation": problem is None and conversation_member(row, key),
            }
            for key, operation in sorted(row.definition.operations.items())[:MEMBER_PREVIEW]
        ]
        + [
            {
                "key": key,
                "type": "skill",
                "member_source": row.origin,
                "title": skill.title[:80],
                "description": skill.description[:120],
            }
            for key, skill in sorted(row.definition.skills.items())[:MEMBER_PREVIEW]
        ]
        if row.definition
        else [],
        "mcp": mcp,
        "verify": verify,
    }
