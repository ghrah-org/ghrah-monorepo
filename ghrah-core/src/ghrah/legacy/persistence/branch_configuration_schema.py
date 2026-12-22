"""Agent 根配置、不可变节点配置和分支头的可重建投影。"""

import json
import sqlite3
from dataclasses import asdict
from hashlib import sha256

from ghrah.legacy.errors import CoreError

TURN_TOOL_SNAPSHOTS = """
CREATE TABLE IF NOT EXISTS turn_tool_snapshots (
    turn_id TEXT NOT NULL REFERENCES turns(turn_id),
    iteration INTEGER NOT NULL CHECK(iteration >= -1),
    configuration_node_id TEXT NOT NULL,
    policy TEXT NOT NULL CHECK (json_valid(policy)),
    PRIMARY KEY (turn_id, iteration)
)
"""

BRANCH_CONFIGURATION_SCHEMA = (
    """
    CREATE TABLE agent_configuration_seeds (
        agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
        configuration TEXT NOT NULL CHECK (json_valid(configuration))
    )
    """,
    """
    CREATE TABLE configuration_parts (
        digest TEXT PRIMARY KEY,
        body TEXT NOT NULL CHECK (json_valid(body))
    )
    """,
    """
    CREATE TABLE node_configurations (
        node_id TEXT PRIMARY KEY REFERENCES agent_events(node_id),
        source_node_id TEXT NOT NULL REFERENCES agent_events(node_id),
        ability TEXT NOT NULL REFERENCES configuration_parts(digest),
        model TEXT NOT NULL REFERENCES configuration_parts(digest),
        assembly TEXT NOT NULL REFERENCES configuration_parts(digest)
    )
    """,
    """
    CREATE TRIGGER inherit_configuration AFTER INSERT ON agent_events
    WHEN NEW.node_id IS NOT NULL
        AND NEW.kind NOT IN ('root','configuration_changed')
        AND (NEW.kind != 'message_adopted' OR EXISTS (
            SELECT 1 FROM delivery_consumptions WHERE delivery_id=NEW.delivery_id AND position>0
        ))
    BEGIN
        INSERT INTO node_configurations
        SELECT NEW.node_id, source_node_id, ability, model, assembly
        FROM node_configurations WHERE node_id=NEW.base_node_id;
        SELECT CASE WHEN changes()!=1 THEN RAISE(ABORT,'missing parent configuration') END;
    END
    """,
    """
    CREATE TRIGGER immutable_configuration BEFORE UPDATE ON configuration_parts
    BEGIN SELECT RAISE(ABORT,'immutable configuration'); END
    """,
    """
    CREATE TRIGGER immutable_node_configuration BEFORE UPDATE ON node_configurations
    BEGIN SELECT RAISE(ABORT,'immutable node configuration'); END
    """,
    """
    CREATE TABLE branch_configuration_snapshots (
        branch_id TEXT PRIMARY KEY REFERENCES action_chain_branches(branch_id),
        head_node_id TEXT NOT NULL,
        source_node_id TEXT NOT NULL REFERENCES action_chain_nodes(node_id),
        origin TEXT NOT NULL CHECK (origin IN ('default', 'node')),
        format_version INTEGER NOT NULL,
        configuration TEXT NOT NULL CHECK (json_valid(configuration))
    )
    """,
    """
    CREATE TRIGGER follow_branch_configuration_head
    AFTER UPDATE OF head_node_id ON action_chain_branches
    WHEN NEW.head_node_id IS NOT NULL
    BEGIN
        UPDATE branch_configuration_snapshots SET head_node_id = NEW.head_node_id
        WHERE branch_id = NEW.branch_id AND head_node_id = OLD.head_node_id;
    END
    """,
)

_SEED_CONFIGURATION = """
    INSERT INTO agent_configuration_seeds (agent_id, configuration)
    SELECT a.agent_id, json_object(
        'model_endpoint', a.model_endpoint, 'system_prompt', a.system_prompt,
        'model_options', json(a.model_options),
        'max_iterations', a.max_iterations,
        'communication_timeout', a.communication_timeout,
        'tool_mode', 'inherit',
        'abilities', json(?),
        'bindings', json('[]')
    )
    FROM agents a
"""


def seed_agent_configuration(db: sqlite3.Connection, agent_id: str) -> None:
    """固定 Agent 创建时的根配置。"""
    from ghrah.legacy.ability.member_bindings import bound_member_ref, is_member_bound
    from ghrah.legacy.agents.service.instance_store import read_instance_members

    members = read_instance_members(db, agent_id) or []
    refs = [asdict(bound_member_ref(item)) for item in members if is_member_bound(item)]
    db.execute(_SEED_CONFIGURATION + " WHERE a.agent_id = ?", (json.dumps(refs), agent_id))


_GROUPS = {
    "ability": ("abilities", "bindings", "tool_mode", "defaults"),
    "model": ("model_endpoint", "model_options", "max_iterations", "communication_timeout"),
    "assembly": ("system_prompt",),
}


def _defaults(db: sqlite3.Connection, agent_id: str) -> list[dict]:
    from ghrah.legacy.ability.member_bindings import bound_member_ref, is_member_bound
    from ghrah.legacy.agents.service.instance_store import read_instance_members

    members = read_instance_members(db, agent_id) or []
    defaults = [
        {"name": name, "binding_id": meta["id"], "ref": asdict(bound_member_ref(entry))}
        for entry in members
        if is_member_bound(entry)
        for name, meta in entry["axes"].get("tools", {}).items()
        if meta.get("default")
    ]
    return sorted(defaults, key=lambda item: item["name"])


def store_configuration(
    db: sqlite3.Connection, node_id: str, data: dict, *, source: str | None = None
) -> None:
    """按内容复用三份完整配置，根和显式配置提交共用同一编码。"""
    data = {"model_options": {}, **data}
    if "defaults" not in data:
        (agent,) = db.execute(
            "SELECT agent_id FROM agent_events WHERE node_id=?", (node_id,)
        ).fetchone()
        data["defaults"] = _defaults(db, agent) if data["tool_mode"] == "inherit" else []
    refs = []
    for name, fields in _GROUPS.items():
        part = {field: data[field] for field in fields if field in data}
        body = json.dumps([1, name, part], ensure_ascii=False, sort_keys=True, allow_nan=False)
        digest = sha256(body.encode()).hexdigest()
        db.execute("INSERT OR IGNORE INTO configuration_parts VALUES (?,?)", (digest, body))
        refs.append(digest)
    db.execute(
        "INSERT INTO node_configurations VALUES (?,?,?,?,?)", (node_id, source or node_id, *refs)
    )


def read_configuration(
    db: sqlite3.Connection, agent_id: str, node_id: str
) -> tuple[str, str, str, dict]:
    """只解引用指定节点，逐份验证版本、类型和摘要。"""
    row = db.execute(
        """SELECT c.*, a.body AS a, m.body AS m, p.body AS p, s.kind, e.branch_id
           FROM node_configurations c JOIN agent_events e USING (node_id)
           JOIN agent_events s ON s.node_id=c.source_node_id AND s.agent_id=e.agent_id
           JOIN configuration_parts a ON a.digest=c.ability
           JOIN configuration_parts m ON m.digest=c.model
           JOIN configuration_parts p ON p.digest=c.assembly
           WHERE c.node_id=? AND e.agent_id=?""",
        (node_id, agent_id),
    ).fetchone()
    if row is None:
        raise CoreError("BRANCH_CONFIGURATION_UNAVAILABLE", "节点配置引用缺失")
    config = {}
    for name, alias in zip(_GROUPS, ("a", "m", "p"), strict=True):
        body = row[alias]
        if sha256(body.encode()).hexdigest() != row[name]:
            raise CoreError("BRANCH_CONFIGURATION_UNAVAILABLE", "节点配置内容损坏")
        match json.loads(body):
            case [1, kind, dict() as values] if kind == name and values.keys() == set(
                _GROUPS[name]
            ):
                config.update(values)
            case _:
                raise CoreError("BRANCH_CONFIGURATION_UNAVAILABLE", "节点配置版本不可用")
    return row["source_node_id"], row["kind"], row["branch_id"], config


def record_root_configuration(db: sqlite3.Connection, agent_id: str, node_id: str) -> None:
    """只在创建根时使用 Agent 的初始配置。"""
    (data,) = db.execute(
        "SELECT configuration FROM agent_configuration_seeds WHERE agent_id=?", (agent_id,)
    ).fetchone()
    store_configuration(db, node_id, json.loads(data))


def record_message_configuration(
    db: sqlite3.Connection, agent_id: str, branch_id: str, parent: str, node_id: str
) -> None:
    """普通领取采用当时的默认工具，派生后的首次领取沿用基点固定的绑定。"""
    source, _, owner, data = read_configuration(db, agent_id, parent)
    if owner == branch_id and data["tool_mode"] == "inherit":
        data["defaults"] = _defaults(db, agent_id)
    store_configuration(db, node_id, data, source=source)
