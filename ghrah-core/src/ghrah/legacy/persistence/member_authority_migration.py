"""把旧授权与工具绑定索引迁入实例成员池。"""

import json
import sqlite3


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        is not None
    )


def _member_key(package: str | None, member: str) -> tuple[str, str]:
    qualified = member if "." in member else f"{package}.{member}"
    return qualified.rsplit(".", 1)[0], qualified.rsplit(".", 1)[1]


def _entry_index(entries: list[dict]) -> dict[tuple[str, str], dict]:
    indexed = {}
    for entry in entries:
        package = entry.get("package") or ".".join(str(entry["member"]).split(".")[:-1])
        indexed[_member_key(package, str(entry["member"]))] = entry
    return indexed


def migrate_member_authority(db: sqlite3.Connection) -> None:
    """将旧表事实合并进 agent_instances.members 后删除旧表。"""
    agents = {
        row[0]: json.loads(row[1] or "[]")
        for row in db.execute("SELECT agent_id, members FROM agent_instances")
    }
    indexed = {agent_id: _entry_index(entries) for agent_id, entries in agents.items()}
    if _has_table(db, "ability_grants"):
        rows = db.execute(
            "SELECT agent_id, package, version, member, source, allowed FROM ability_grants"
        )
        for agent_id, package, version, member, source, allowed in rows:
            key = _member_key(package, member)
            entry = indexed.get(agent_id, {}).get(key)
            if entry is None:
                raise ValueError(f"旧授权成员不在实例成员池中：{agent_id} {key}")
            axes = entry.setdefault("axes", {})
            if allowed:
                axes.update(visible=True, bind=True)
                if not entry.get("version"):
                    entry["version"] = version
                if source == "admin":
                    axes["grant_source"] = "admin"
                    axes.pop("admin_denied", None)
            else:
                axes.update(bind=False, visible=True)
                if source == "admin":
                    axes.update(grant_source="admin", admin_denied=True)
                axes.pop("tools", None)
    if _has_table(db, "tool_bindings"):
        rows = db.execute(
            "SELECT binding_id, agent_id, name, package, version, member, agent_default "
            "FROM tool_bindings"
        )
        for binding_id, agent_id, name, package, version, member, agent_default in rows:
            key = _member_key(package, member)
            entry = indexed.get(agent_id, {}).get(key)
            if entry is None:
                raise ValueError(f"旧工具绑定成员不在实例成员池中：{agent_id} {key}")
            axes = entry.setdefault("axes", {})
            axes.update(visible=True, bind=True)
            if not entry.get("version"):
                entry["version"] = version
            tools = axes.setdefault("tools", {})
            tools.setdefault(name, {"id": binding_id, "default": bool(agent_default)})
    for agent_id, entries in agents.items():
        db.execute(
            "UPDATE agent_instances SET members = ? WHERE agent_id = ?",
            (json.dumps(entries, ensure_ascii=False, separators=(",", ":")), agent_id),
        )
    db.execute("DROP TABLE IF EXISTS tool_bindings")
    db.execute("DROP TABLE IF EXISTS ability_grants")
