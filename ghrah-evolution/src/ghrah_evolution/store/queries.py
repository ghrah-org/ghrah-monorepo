# ruff: noqa: E501
"""运行只读投影；读取时附带候选索引和完整脱敏经验单元。"""

from __future__ import annotations

from typing import Any

from ..domain.models import EvolutionError
from .store import _loads


def get_run(store: Any, run_id: str) -> dict[str, Any]:
    """读取运行摘要与候选索引。"""
    with store._connect() as connection:
        row = connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise EvolutionError("RUN_NOT_FOUND", "运行不存在")
        view = store._run_view(connection, row)
        view["units"] = [
            {
                "id": item["id"],
                "ordinal": item["ordinal"],
                "kind": item["kind"],
                "target_member": item["target_member"],
                "payload": _loads(item["payload_json"]),
            }
            for item in connection.execute(
                "SELECT * FROM experience_units WHERE run_id=? ORDER BY ordinal", (run_id,)
            )
        ]
        return view


def list_runs(
    store: Any,
    *,
    limit: int = 50,
    cursor: str | None = None,
    status: str | None = None,
    policy_id: str | None = None,
    target_id: str | None = None,
) -> dict[str, Any]:
    """按创建时间倒序分页，过滤只看摘要不膨胀证据。"""
    limit = min(max(int(limit), 1), 100)
    offset = int(cursor) if cursor else 0
    sql = "SELECT * FROM runs WHERE 1=1"
    params: list[Any] = []
    if status is not None:
        sql += " AND status=?"
        params.append(status)
    if policy_id is not None:
        sql += " AND policy_id=?"
        params.append(policy_id)
    sql += " ORDER BY created_at DESC,id DESC"
    with store._connect() as connection:
        rows = connection.execute(sql, params).fetchall()
        if target_id is not None:
            rows = [row for row in rows if _loads(row["target_json"]).get("id") == target_id]
        page = rows[offset : offset + limit]
        items = []
        for row in page:
            target = _loads(row["target_json"])
            count = connection.execute(
                "SELECT COUNT(*) FROM candidates WHERE run_id=?", (row["id"],)
            ).fetchone()[0]
            items.append(
                {
                    "id": row["id"],
                    "status": row["status"],
                    "stage": row["stage"],
                    "target_id": target.get("id"),
                    "target_member": target.get("member"),
                    "policy_id": row["policy_id"],
                    "candidate_count": count,
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }
            )
    next_cursor = str(offset + limit) if offset + limit < len(rows) else None
    return {"items": items, "next_cursor": next_cursor}
