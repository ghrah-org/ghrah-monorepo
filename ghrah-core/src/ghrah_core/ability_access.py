"""按 Agent 核定授权、绑定工具并在执行前重新检查。"""

import json
import sqlite3
from collections.abc import Iterable, Mapping
from uuid import uuid4

from .ability_catalog import AbilityCatalog, require_member
from .ability_records import (
    BoundTool,
    GrantDecision,
    JsonValue,
    ToolHandler,
    ToolRef,
    ToolSpec,
    encode_tool_json,
)
from .agent_directory import AgentRun, require_agent, require_run
from .database import transaction
from .errors import CoreError
from .validation import identifier

VISIBLE_TOOLS = """
SELECT b.binding_id, b.name, b.package, b.version, b.member, m.description, m.parameters
FROM tool_bindings b JOIN allowed_tool_grants g USING (agent_id, package, version, member)
JOIN ability_members m USING (package, version, member)
WHERE b.agent_id = ?
"""


def _bound_tool(row: sqlite3.Row) -> BoundTool:
    ref = ToolRef(row["package"], row["version"], row["member"])
    return BoundTool(
        row["binding_id"],
        row["name"],
        ref,
        ToolSpec(ref.member, row["description"], json.loads(row["parameters"])),
    )


def _remove_denied_bindings(db: sqlite3.Connection, agent_id: str) -> None:
    db.execute(
        """
        DELETE FROM tool_bindings AS b WHERE b.agent_id = ? AND NOT EXISTS (
            SELECT 1 FROM allowed_tool_grants g WHERE (g.agent_id, g.package, g.version, g.member)
                = (b.agent_id, b.package, b.version, b.member)
        )
    """,
        (agent_id,),
    )


class AbilityAccess:
    """宿主写入授权，Agent 实例只能调用当下仍有效的绑定。"""

    def __init__(self, db: sqlite3.Connection, handlers: Mapping[ToolRef, ToolHandler]) -> None:
        self._db = db
        self._handlers = dict(handlers)
        self.catalog = AbilityCatalog(db)

    def explain(self, agent_id: str, ref: ToolRef) -> GrantDecision:
        """说明一个工具成员对该 Agent 的有效权限及来源。"""
        require_agent(self._db, agent_id)
        require_member(self._db, ref)
        row = self._db.execute(
            """
            SELECT source, allowed FROM ability_grants
            WHERE (agent_id, package, version, member) = (?, ?, ?, ?)
            ORDER BY source LIMIT 1
        """,
            (agent_id, ref.package, ref.version, ref.member),
        ).fetchone()
        if row is None:
            return GrantDecision(False, None)
        return GrantDecision(bool(row["allowed"]), row["source"])

    def grant(self, agent_id: str, ref: ToolRef) -> None:
        """为该 Agent 持久化管理员授权。"""
        self._admin_decision(agent_id, ref, True)

    def revoke(self, agent_id: str, ref: ToolRef) -> None:
        """记录管理员撤销，并移除对此成员不再有效的绑定。"""
        self._admin_decision(agent_id, ref, False)

    def _admin_decision(self, agent_id: str, ref: ToolRef, allowed: bool) -> None:
        with transaction(self._db) as db:
            require_agent(db, agent_id)
            require_member(db, ref)
            db.execute(
                """
                INSERT INTO ability_grants (agent_id, package, version, member, source, allowed)
                VALUES (?, ?, ?, ?, 'admin', ?)
                ON CONFLICT(agent_id, package, version, member, source)
                DO UPDATE SET allowed = excluded.allowed
            """,
                (agent_id, ref.package, ref.version, ref.member, allowed),
            )
            if not allowed:
                _remove_denied_bindings(db, agent_id)

    def apply_template_grants(self, agent_id: str, refs: Iterable[ToolRef]) -> None:
        """替换宿主核定的模板授予集合，保留管理员的显式决策。"""
        desired = set(refs)
        with transaction(self._db) as db:
            require_agent(db, agent_id)
            for ref in desired:
                require_member(db, ref)
            db.execute(
                "DELETE FROM ability_grants WHERE agent_id = ? AND source = 'template'",
                (agent_id,),
            )
            db.executemany(
                """
                INSERT INTO ability_grants (agent_id, package, version, member, source, allowed)
                VALUES (?, ?, ?, ?, 'template', 1)
            """,
                ((agent_id, ref.package, ref.version, ref.member) for ref in desired),
            )
            _remove_denied_bindings(db, agent_id)

    def bind(self, agent_id: str, name: str, ref: ToolRef) -> BoundTool:
        """为一个已获授权的工具成员配置模型可用的名字。"""
        identifier(name, "工具绑定名")
        with transaction(self._db) as db:
            if not self.explain(agent_id, ref).allowed:
                raise CoreError("ABILITY_DENIED", "Agent 尚未获授该能力成员")
            existing = db.execute(VISIBLE_TOOLS + " AND b.name = ?", (agent_id, name)).fetchone()
            if existing is not None:
                bound = _bound_tool(existing)
                if bound.ref != ref:
                    raise CoreError("TOOL_NAME_CONFLICT", "Agent 的工具绑定名已占用")
                return bound
            db.execute(
                """
                INSERT INTO tool_bindings (binding_id, agent_id, name, package, version, member)
                VALUES (?, ?, ?, ?, ?, ?)
            """,
                (uuid4().hex, agent_id, name, ref.package, ref.version, ref.member),
            )
            return _bound_tool(
                db.execute(VISIBLE_TOOLS + " AND b.name = ?", (agent_id, name)).fetchone()
            )

    def unbind(self, agent_id: str, name: str) -> bool:
        """移除一个模型工具名，保留底层授权。"""
        require_agent(self._db, agent_id)
        return (
            self._db.execute(
                "DELETE FROM tool_bindings WHERE agent_id = ? AND name = ?", (agent_id, name)
            ).rowcount
            == 1
        )

    def tools(self, run: AgentRun) -> tuple[BoundTool, ...]:
        """投影本次运行已获授权且宿主可以执行的工具。"""
        require_run(self._db, run)
        bound = map(
            _bound_tool,
            self._db.execute(VISIBLE_TOOLS + " ORDER BY b.name", (run.agent_id,)),
        )
        return tuple(tool for tool in bound if tool.ref in self._handlers)

    async def execute(
        self, run: AgentRun, bound: BoundTool, arguments: dict[str, JsonValue]
    ) -> JsonValue:
        """重新核定精确绑定后，由注入的效果宿主执行工具。"""
        require_run(self._db, run)
        row = self._db.execute(
            VISIBLE_TOOLS + " AND b.binding_id = ?", (run.agent_id, bound.binding_id)
        ).fetchone()
        if row is None:
            raise CoreError("ABILITY_DENIED", "工具绑定已失效")
        ref = ToolRef(row["package"], row["version"], row["member"])
        handler = self._handlers.get(ref)
        if handler is None:
            raise CoreError("TOOL_UNAVAILABLE", "当前宿主没有该工具的执行入口")
        if not isinstance(arguments, dict):
            raise CoreError("INVALID_TOOL_JSON", "工具调用参数必须是 JSON 对象")
        payload = json.loads(encode_tool_json(arguments))
        try:
            result = await handler(run, payload)
        except CoreError:
            raise
        except Exception as exc:
            raise CoreError("TOOL_FAILED", "工具执行失败") from exc
        return json.loads(encode_tool_json(result))
