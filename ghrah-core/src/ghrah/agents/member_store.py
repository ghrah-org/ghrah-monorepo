"""Agent 装配成员完整定义与精确引用在 Core 数据库内的读写。"""

import json
import sqlite3
from collections.abc import Iterable
from typing import Any

from ghrah.ability.package.member import Member
from ghrah.agents.assembly_members import AssemblyEntry

__all__ = ["read_assembly_entries", "read_assembly_members", "write_assembly_members"]


def _encode(entries: Iterable[AssemblyEntry]) -> str:
    ordered = sorted(
        entries,
        key=lambda item: (item.ref.package, item.ref.version, item.ref.member),
    )
    return json.dumps(
        [
            {
                "member": entry.member.to_wire(),
                "ref": {
                    "package": entry.ref.package,
                    "version": entry.ref.version,
                    "member": entry.ref.member,
                },
            }
            for entry in ordered
        ],
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def write_assembly_members(
    db: sqlite3.Connection, agent_id: str, entries: Iterable[AssemblyEntry]
) -> None:
    """在调用方事务内写入完整 Member 定义及其被选择的精确成员引用。"""
    if not db.in_transaction:
        raise RuntimeError("装配成员快照须在写事务内提交")
    cursor = db.execute(
        "UPDATE agents SET members = ? WHERE agent_id = ?", (_encode(entries), agent_id)
    )
    if cursor.rowcount != 1:
        raise sqlite3.IntegrityError("Agent 不存在，无法保存装配成员")


def read_assembly_entries(db: sqlite3.Connection, agent_id: str) -> tuple[AssemblyEntry, ...]:
    """读取快照中的原始 Member 和创建时选定的安装版本引用。"""
    from ghrah.ability.records import ToolRef

    row = db.execute("SELECT members FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
    if row is None or row["members"] is None:
        return ()
    raw: Any = json.loads(row["members"])
    if not isinstance(raw, list):
        raise ValueError("Agent 装配成员快照不是列表")
    entries: list[AssemblyEntry] = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"member", "ref"}:
            raise ValueError("Agent 装配成员快照项无效")
        definition = item["member"]
        ref = item["ref"]
        if (
            not isinstance(definition, dict)
            or not isinstance(ref, dict)
            or set(ref)
            != {
                "package",
                "version",
                "member",
            }
        ):
            raise ValueError("Agent 装配成员引用无效")
        if not all(isinstance(ref[key], str) and ref[key] for key in ref):
            raise ValueError("Agent 装配成员引用字段无效")
        entries.append(
            AssemblyEntry(
                Member.from_wire(definition),
                ToolRef(ref["package"], ref["version"], ref["member"]),
            )
        )
    return tuple(entries)


def read_assembly_members(db: sqlite3.Connection, agent_id: str) -> tuple[dict, ...]:
    """读取 Agent 持有的完整 Member wire 列表；旧模板 Agent 返回空元组。"""
    return tuple(entry.member.to_wire() for entry in read_assembly_entries(db, agent_id))
