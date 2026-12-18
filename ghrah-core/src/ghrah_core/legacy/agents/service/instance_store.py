"""Agent 实例的完整配置与成员定义快照。"""

import json
import sqlite3
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol
from uuid import uuid4

if TYPE_CHECKING:
    from ghrah_core.legacy.ability.records import ToolRef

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
    row = db.execute("SELECT * FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
    if row is None:
        raise ValueError("新建 Agent 缺少身份记录")
    refs = list(visible or ())
    chosen = None if selected is None else set(selected)
    members = []
    mcp_refs: set[str] = set()
    for ref in sorted(refs, key=lambda item: (item.package, item.version, item.member)):
        definition = library.member(ref)
        member = {key: definition[key] for key in _MEMBER_KEYS}
        member["version"] = ref.version
        member["data"] = dict(member["data"])
        mcp = member["data"].pop("mcp", None)
        if mcp is not None:
            mcp_refs.add(mcp["server"])
            member["type"] = "mcp"
            member["data"].update(server=mcp["server"], tool=mcp["tool"])
            if mcp.get("read_only"):
                member["data"]["read_only"] = True
        bound = ref in chosen if chosen is not None else False
        axes: dict = {"visible": True, "bind": bound}
        alias = str(definition.get("member", ref.member)).rsplit(".", 1)[-1]
        if bound and definition.get("type") != "skill" and alias != "conversation":
            axes["tools"] = {alias: {"id": uuid4().hex, "default": True}}
        member["axes"] = axes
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


def read_instance_members(db: sqlite3.Connection, agent_id: str) -> list[dict] | None:
    """读取实例成员池快照；旧实例尚未建立快照时返回空值。"""
    row = db.execute(
        "SELECT members FROM agent_instances WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    return None if row is None else json.loads(row["members"])


def write_instance_members(db: sqlite3.Connection, agent_id: str, members: list[dict]) -> None:
    """在当前事务中保存实例成员池的完整快照。"""
    payload = json.dumps(members, ensure_ascii=False, sort_keys=True)
    cursor = db.execute(
        "UPDATE agent_instances SET members = ?, updated_at = ? WHERE agent_id = ?",
        (payload, _now(), agent_id),
    )
    if cursor.rowcount == 1:
        return
    row = db.execute(
        "SELECT a.*, COALESCE(c.name, a.name) AS snapshot_name FROM agents a "
        "LEFT JOIN agent_creations c ON c.agent_id = a.agent_id WHERE a.agent_id = ?",
        (agent_id,),
    ).fetchone()
    if row is None:
        return
    config = _config(row, agent_id, row["snapshot_name"])
    now = _now()
    db.execute(
        "INSERT INTO agent_instances (agent_id, name, config, members, surface, mcp_refs, "
        "incarnation_id, created_at, updated_at) VALUES (?, ?, ?, ?, NULL, '[]', NULL, ?, ?)",
        (
            agent_id,
            row["snapshot_name"],
            json.dumps(config, ensure_ascii=False, sort_keys=True),
            payload,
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


def delete_instance(db: sqlite3.Connection, agent_id: str) -> None:
    """在 Agent 完成退役后移除其实例快照。"""
    db.execute("DELETE FROM agent_instances WHERE agent_id = ?", (agent_id,))
