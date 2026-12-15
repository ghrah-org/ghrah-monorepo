"""从持久化的完整 Member 快照派生只读的模型工具投影。"""

import hashlib
import json
import sqlite3
from uuid import NAMESPACE_URL, uuid5

from ghrah.ability.records import BoundTool, ToolRef, ToolSpec
from ghrah.agents.assembly_members import AssemblyEntry
from ghrah.agents.member_store import read_assembly_entries

__all__ = ["assembled_tools", "assembly_refs", "is_assembly_agent"]


def _names(entries: list[AssemblyEntry]) -> list[str]:
    keys = [entry.member.key for entry in entries]
    used: set[str] = set()
    names: list[str] = []
    for entry in entries:
        name = entry.member.key
        if keys.count(name) > 1:
            ref = entry.ref
            digest = hashlib.sha1(f"{ref.package}:{ref.version}:{ref.member}".encode()).hexdigest()[
                :8
            ]
            name = f"{name[:54]}__{digest}"
        if name in used:
            raise ValueError("装配工具名投影冲突")
        used.add(name)
        names.append(name)
    return names


def _operations(db: sqlite3.Connection, agent_id: str) -> list[AssemblyEntry]:
    return [
        entry
        for entry in read_assembly_entries(db, agent_id)
        if entry.member.type == "operation" and entry.member.data.get("expose") is not False
    ]


def is_assembly_agent(db: sqlite3.Connection, agent_id: str) -> bool:
    """判断 Agent 是否由完整 Member 快照装配；旧模板 Agent 返回 False。"""
    rows = db.execute("SELECT members FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
    return rows is not None and rows["members"] is not None


def assembly_refs(db: sqlite3.Connection, agent_id: str) -> tuple[ToolRef, ...] | None:
    """返回装配快照保存的精确成员引用；旧模板返回 None。"""
    if not is_assembly_agent(db, agent_id):
        return None
    return tuple(entry.ref for entry in read_assembly_entries(db, agent_id))


def assembled_tools(db: sqlite3.Connection, agent_id: str) -> tuple[BoundTool, ...]:
    """把快照中的 operation/mcp 完整定义投影为派生模型工具。"""
    entries = _operations(db, agent_id)
    names = _names(entries)
    tools: list[BoundTool] = []
    for name, entry in zip(names, entries, strict=True):
        member, ref = entry.member, entry.ref
        parameters = member.data.get("input_schema")
        if not isinstance(parameters, dict):
            parameters = {"type": "object", "properties": {}}
        description = member.data.get("description")
        if not isinstance(description, str):
            description = str(member.data.get("title") or ref.member)
        identity = f"ghrah:assembly:{agent_id}:{ref.package}:{ref.version}:{ref.member}"
        binding_id = str(uuid5(NAMESPACE_URL, identity))
        tools.append(
            BoundTool(
                binding_id,
                name,
                ref,
                ToolSpec(member.key, description, json.loads(json.dumps(parameters))),
            )
        )
    return tuple(tools)
