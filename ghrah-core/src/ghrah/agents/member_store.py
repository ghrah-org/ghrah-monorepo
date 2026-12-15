# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Agent 装配成员快照在 Core 数据库内的读写。

写入只发生在 Agent 创建事务内，与身份、授权、默认绑定共同提交；读取按
Agent 返回定义态快照，供装配查询与运行期重建上下文使用。
"""

import json
import sqlite3
from collections.abc import Iterable

from ghrah.agents.assembly_members import AssemblyMember

_INSERT = """
INSERT INTO agent_assembly_members
    (agent_id, member, namespace, name, type, version, ability_type, visible, bind, binding, data)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_SELECT = """
SELECT member, namespace, name, type, version, ability_type, visible, bind, binding, data
FROM agent_assembly_members
WHERE agent_id = ?
ORDER BY member
"""


def _encode(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def insert_assembly_members(
    db: sqlite3.Connection, agent_id: str, members: Iterable[AssemblyMember]
) -> None:
    """在调用方事务内写入解析后的成员定义与轴。"""
    db.executemany(
        _INSERT,
        (
            (
                agent_id,
                member.member,
                member.namespace,
                member.name,
                member.type,
                member.version,
                member.ability_type,
                int(member.axes.visible),
                int(member.axes.bind),
                member.binding,
                _encode(dict(member.data)),
            )
            for member in members
        ),
    )


def read_assembly_members(db: sqlite3.Connection, agent_id: str) -> tuple[dict, ...]:
    """读取 Core 持有的 Agent 成员快照，按成员全名排序。"""
    return tuple(
        {
            "member": row["member"],
            "namespace": row["namespace"],
            "name": row["name"],
            "type": row["type"],
            "version": row["version"],
            "ability_type": row["ability_type"],
            "axes": {"visible": bool(row["visible"]), "bind": bool(row["bind"])},
            "binding": row["binding"],
            "data": json.loads(row["data"]),
        }
        for row in db.execute(_SELECT, (agent_id,))
    )


__all__ = ["insert_assembly_members", "read_assembly_members"]
