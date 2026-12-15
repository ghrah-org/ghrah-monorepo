# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Agent 装配成员快照的持久结构。

创建 Agent 时把解析后的成员定义与轴一并写入本表；之后读取成员只以 Core
持有的快照为准，不再依赖调用方再次提交声明。
"""

ASSEMBLY_MEMBERS = """
CREATE TABLE agent_assembly_members (
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    member TEXT NOT NULL CHECK (length(member) > 0),
    namespace TEXT NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('operation', 'skill', 'mcp')),
    version TEXT NOT NULL,
    ability_type TEXT NOT NULL CHECK (ability_type IN ('kernel', 'external')),
    visible INTEGER NOT NULL CHECK (visible IN (0, 1)),
    bind INTEGER NOT NULL CHECK (bind IN (0, 1)),
    binding TEXT,
    data TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(data)),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (agent_id, member)
)
"""

__all__ = ["ASSEMBLY_MEMBERS"]
