"""Agent 实例的完整配置与成员定义快照。"""

import json
import sqlite3
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from ghrah.ability.records import ToolRef

SCHEMA_COMPONENT = "agent_instance_store"
SCHEMA_VERSION = 1
SCHEMA = (
    """CREATE TABLE agent_instances (
    agent_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    config TEXT NOT NULL,
    members TEXT NOT NULL,
    surface TEXT,
    mcp_refs TEXT NOT NULL DEFAULT '[]',
    incarnation_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)""",
    """CREATE TABLE agent_schema_versions (
    component TEXT PRIMARY KEY,
    version INTEGER NOT NULL
)""",
)
_MEMBER_KEYS = ("namespace", "name", "member", "type", "version", "ability_type", "data")


class MemberCatalog(Protocol):
    """提供版本化成员定义的目录。"""

    def member(self, ref: ToolRef) -> dict:
        """读取成员定义及当前状态。"""
        ...


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _model_overrides(options: dict) -> dict:
    return {
        "extra_params": {},
        "max_tokens": options.get("max_output_tokens"),
        "temperature": options.get("temperature"),
        "top_k": options.get("top_k"),
        "top_p": options.get("top_p"),
    }


def _config(
    row: sqlite3.Row,
    agent_id: str,
    name: str,
    *,
    cluster_context_injection: bool = False,
    context: object = None,
    description: str = "",
    environment_context_injection: bool = False,
    window: object = None,
    workspace_root: object = None,
) -> dict:
    return {
        "agent_id": agent_id,
        "cluster_context_injection": cluster_context_injection,
        "communication_timeout": row["communication_timeout"],
        "context": context,
        "description": description,
        "endpoint_name": row["model_endpoint"],
        "environment_context_injection": environment_context_injection,
        "max_iterations": row["max_iterations"],
        "model_overrides": _model_overrides(json.loads(row["model_options"])),
        "name": name,
        "system_prompt": row["system_prompt"],
        "window": window,
        "workspace_root": workspace_root,
    }


def record_created_instance(
    db: sqlite3.Connection,
    agent_id: str,
    name: str,
    library: MemberCatalog,
    *,
    visible: tuple[ToolRef, ...] | None = None,
    selected: tuple[ToolRef, ...] | None = None,
) -> None:
    """把新建 Agent 的完整配置和冻结成员定义写入实例表。"""
    from ghrah.ability.records import ToolRef

    row = db.execute("SELECT * FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
    if row is None:
        raise ValueError("新建 Agent 缺少身份记录")
    granted = [
        ToolRef(r["package"], r["version"], r["member"])
        for r in db.execute(
            "SELECT package, version, member FROM allowed_tool_grants "
            "WHERE agent_id = ? ORDER BY package, version, member",
            (agent_id,),
        )
    ]
    refs = list(visible) if visible is not None else granted
    bound = {
        f"{r['package']}.{r['member']}"
        for r in db.execute(
            "SELECT package, member FROM tool_bindings WHERE agent_id = ?", (agent_id,)
        )
    }
    chosen = None if selected is None else set(selected)
    members = []
    mcp_refs: set[str] = set()
    for ref in sorted(refs, key=lambda item: (item.package, item.version, item.member)):
        definition = library.member(ref)
        member = {key: definition[key] for key in _MEMBER_KEYS}
        member["data"] = dict(member["data"])
        mcp = member["data"].pop("mcp", None)
        if mcp is not None:
            mcp_refs.add(mcp["server"])
            member["type"] = "mcp"
            member["data"].update(server=mcp["server"], tool=mcp["tool"])
            if mcp.get("read_only"):
                member["data"]["read_only"] = True
        member["axes"] = {
            "visible": True,
            "bind": (ref in chosen if chosen is not None else definition["member"] in bound),
        }
        members.append(member)
    config = _config(row, agent_id, name)
    now = _now()
    db.execute(
        """INSERT INTO agent_instances (
               agent_id, name, config, members, surface, mcp_refs, incarnation_id,
               created_at, updated_at
           ) VALUES (?, ?, ?, ?, NULL, ?, NULL, ?, ?)""",
        (
            agent_id,
            name,
            json.dumps(config, ensure_ascii=False, sort_keys=True),
            json.dumps(members, ensure_ascii=False, sort_keys=True),
            json.dumps(sorted(mcp_refs), ensure_ascii=False),
            now,
            now,
        ),
    )


def sync_instance_config(db: sqlite3.Connection, agent_id: str) -> None:
    """将身份目录中的当前配置同步到完整实例快照。"""
    row = db.execute(
        "SELECT a.*, COALESCE(c.name, a.name) AS snapshot_name FROM agents a "
        "LEFT JOIN agent_creations c ON c.agent_id = a.agent_id WHERE a.agent_id = ?",
        (agent_id,),
    ).fetchone()
    if row is None:
        return
    legacy = db.execute(
        "SELECT config FROM agent_instances WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    if legacy is None:
        return
    old = json.loads(legacy["config"])
    config = _config(
        row,
        agent_id,
        row["snapshot_name"],
        cluster_context_injection=old.get("cluster_context_injection", False),
        context=old.get("context"),
        description=old.get("description", ""),
        environment_context_injection=old.get("environment_context_injection", False),
        window=old.get("window"),
        workspace_root=old.get("workspace_root"),
    )
    db.execute(
        "UPDATE agent_instances SET name = ?, config = ?, updated_at = ? WHERE agent_id = ?",
        (
            row["snapshot_name"],
            json.dumps(config, ensure_ascii=False, sort_keys=True),
            _now(),
            agent_id,
        ),
    )


def sync_instance_bindings(db: sqlite3.Connection, agent_id: str) -> None:
    """将当前工具绑定投影到实例成员快照的绑定轴。"""
    from ghrah.ability.system_entries import SYSTEM_ENTRIES

    legacy = db.execute(
        "SELECT members FROM agent_instances WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    if legacy is None:
        return
    members = json.loads(legacy["members"])
    bound = {
        f"{r['package']}.{r['member']}"
        for r in db.execute(
            "SELECT package, member FROM tool_bindings WHERE agent_id = ?", (agent_id,)
        )
    }
    granted = {
        f"{r['package']}.{r['member']}"
        for r in db.execute(
            "SELECT package, member FROM allowed_tool_grants WHERE agent_id = ?",
            (agent_id,),
        )
    }
    changed = False
    for member in members:
        axes = member.setdefault("axes", {"visible": True, "bind": False})
        package = f"{member['namespace']}.{member['name']}"
        member_name = member["member"].rsplit(".", 1)[-1]
        full = f"{package}.{member_name}"
        system = any(
            entry.package == package and entry.member == member_name for entry in SYSTEM_ENTRIES
        )
        direct = member["type"] != "skill" and not system and member["member"] != "conversation"
        wanted = full in bound if direct else full in granted
        changed = changed or axes.get("bind") != wanted
        axes["bind"] = wanted
    if changed:
        db.execute(
            "UPDATE agent_instances SET members = ?, updated_at = ? WHERE agent_id = ?",
            (json.dumps(members, ensure_ascii=False, sort_keys=True), _now(), agent_id),
        )


def delete_instance(db: sqlite3.Connection, agent_id: str) -> None:
    """在 Agent 完成退役后移除其实例快照。"""
    db.execute("DELETE FROM agent_instances WHERE agent_id = ?", (agent_id,))
