"""从 Core 执行事实导出固定执行代的只读规范证据。"""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from ghrah.ability_authority.store import AuthorityStore, StoredVersion
from ghrah.legacy.errors import CoreError

_PROTOCOL = "ghrah.evidence/v1"
_MAX_TEXT = 65536
_SOURCE_FIELDS = (
    "project_id",
    "agent_id",
    "branch_id",
    "execution_generation",
    "through_turn_id",
    "protocol",
)


def _cursor(source: dict[str, Any], after: int) -> str:
    """编码绑定来源的不可解释分页游标。"""
    digest = hashlib.sha256(
        json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:24]
    raw = json.dumps({"v": 1, "after": after, "source": digest}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _after(cursor: str, source: dict[str, Any]) -> int:
    """校验游标完整性和来源一致性，返回已读序号。"""
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        data = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise CoreError("INVALID_CURSOR", "证据游标无效") from exc
    if not isinstance(data, dict) or set(data) != {"v", "after", "source"} or data["v"] != 1:
        raise CoreError("INVALID_CURSOR", "证据游标无效")
    expected = _cursor(source, data["after"])
    if cursor != expected or not isinstance(data["after"], int) or data["after"] < 0:
        raise CoreError("INVALID_CURSOR", "证据游标无效或不属于当前来源")
    return data["after"]


def _bounded(value: str) -> tuple[str, bool]:
    """限制单个正文的长度并明确报告截断。"""
    return (value[:_MAX_TEXT], True) if len(value) > _MAX_TEXT else (value, False)


class EvidenceProjector:
    """以只读快照方式读取 Core 执行库，并由权威库解析当轮成员版本。"""

    def __init__(self, database: str | Path, authority: AuthorityStore) -> None:
        self._authority = authority
        path = Path(database).resolve()
        self._db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)
        self._db.row_factory = sqlite3.Row

    def close(self) -> None:
        """关闭只读执行库连接。"""
        self._db.close()

    def read(
        self,
        *,
        source: dict[str, Any],
        cursor: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """返回固定来源的一页规范证据；来源不完整或不可归属时明确失败。"""
        checked = self._source(source)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise CoreError("INVALID_ARGUMENT", "limit 必须是 1..500 的整数")
        after = 0 if cursor is None else _after(cursor, checked)
        rows = self._prefix(checked)
        versions = {
            (version.package_name, version.package_version): version
            for version in self._authority.versions()
        }
        items: list[dict[str, Any]] = []
        for delivery in rows:
            self._turn_items(checked, delivery, versions, items)
        for seq, item in enumerate(items, 1):
            item["seq"] = seq
        end = after + limit
        page = [item for item in items if item["seq"] > after][:limit]
        next_cursor = _cursor(checked, end) if end < len(items) else None
        return {
            "source": checked,
            "items": page,
            "next_cursor": next_cursor,
            "complete": next_cursor is None,
            "omitted_count": 0,
        }

    def _source(self, raw: dict[str, Any]) -> dict[str, Any]:
        """核验来源形状与协议版本。"""
        if not isinstance(raw, dict) or set(raw) != set(_SOURCE_FIELDS):
            raise CoreError("INVALID_ARGUMENT", "证据来源字段不完整或多余")
        for key in ("project_id", "agent_id", "branch_id", "through_turn_id"):
            if not isinstance(raw[key], str) or not raw[key]:
                raise CoreError("INVALID_ARGUMENT", f"证据来源字段 {key} 无效")
        generation = raw["execution_generation"]
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
            raise CoreError("INVALID_ARGUMENT", "execution_generation 必须是正整数")
        if raw["protocol"] != _PROTOCOL:
            raise CoreError("NOT_SUPPORTED", "不支持的证据协议版本")
        return {key: raw[key] for key in _SOURCE_FIELDS}

    def _prefix(self, source: dict[str, Any]) -> list[sqlite3.Row]:
        """核验完成轮次并返回该执行代至终轮为止的稳定前缀。"""
        through = self._db.execute(
            "SELECT d.* FROM turns t JOIN deliveries d ON d.delivery_id = t.delivery_id "
            "WHERE t.turn_id = ?",
            (source["through_turn_id"],),
        ).fetchone()
        identity = (
            source["agent_id"],
            source["branch_id"],
            source["execution_generation"],
        )
        if (
            through is None
            or tuple(through[key] for key in ("agent_id", "branch_id", "execution_generation"))
            != identity
        ):
            raise CoreError("EVIDENCE_UNAVAILABLE", "固定执行代的终轮不存在或不属于该来源")
        if through["state"] != "completed":
            raise CoreError("EVIDENCE_UNAVAILABLE", "固定执行代的终轮尚未完成")
        linked = self._db.execute(
            "SELECT 1 FROM room_message_links WHERE message_id = ? AND project_id = ?",
            (through["message_id"], source["project_id"]),
        ).fetchone()
        if linked is None:
            raise CoreError("EVIDENCE_UNAVAILABLE", "固定执行代不属于指定项目")
        rows = self._db.execute(
            "SELECT d.*, m.text AS user_text, m.kind AS user_kind, "
            "reply.text AS reply_text "
            "FROM deliveries d JOIN messages m ON m.message_id = d.message_id "
            "LEFT JOIN messages reply ON reply.message_id = d.reply_message_id "
            "WHERE d.agent_id = ? AND d.branch_id = ? AND d.execution_generation = ? "
            "AND d.state = 'completed' AND d.sequence <= ? ORDER BY d.sequence",
            (*identity, through["sequence"]),
        ).fetchall()
        if not rows:
            raise CoreError("EVIDENCE_UNAVAILABLE", "固定执行代没有可用证据")
        return rows

    def _turn_items(
        self,
        source: dict[str, Any],
        delivery: sqlite3.Row,
        versions: dict[tuple[str, str], StoredVersion],
        items: list[dict[str, Any]],
    ) -> None:
        """把一个已完成轮次规范化为基础消息、工具调用和最终回复。"""
        turn_id = self._db.execute(
            "SELECT turn_id FROM turns WHERE delivery_id = ?", (delivery["delivery_id"],)
        ).fetchone()
        if turn_id is None:
            raise CoreError("EVIDENCE_UNAVAILABLE", "执行代缺少轮次证据")
        tid = turn_id["turn_id"]
        snapshot = self._db.execute(
            "SELECT members FROM turn_applied_abilities WHERE turn_id = ?", (tid,)
        ).fetchone()
        if snapshot is None:
            raise CoreError("EVIDENCE_UNAVAILABLE", "该执行代没有冻结的成员归属快照")
        nodes = {
            row["kind"]: row["recorded_at"]
            for row in self._db.execute(
                "SELECT kind, recorded_at FROM action_chain_nodes WHERE turn_id = ? "
                "ORDER BY sequence DESC",
                (tid,),
            )
        }
        if "turn_completed" not in nodes:
            raise CoreError("EVIDENCE_UNAVAILABLE", "执行代包含缺少完成节点的轮次")
        applied = self._applied(json.loads(snapshot["members"]), versions)
        user_time = delivery["submitted_at"] or nodes.get("turn_started")
        items.append(
            {
                "kind": "message",
                "turn_id": tid,
                "occurred_at": user_time,
                "message_id": delivery["message_id"],
                "role": "user",
                "text": delivery["user_text"],
            }
        )
        calls = self._db.execute(
            "SELECT * FROM managed_tool_calls WHERE turn_id = ? ORDER BY model_step, position",
            (tid,),
        ).fetchall()
        for call in calls:
            if call["state"] != "returned":
                raise CoreError("EVIDENCE_UNAVAILABLE", "已完成轮次包含尚未结算的工具调用")
            items.append(
                {
                    "kind": "tool_call",
                    "turn_id": tid,
                    "occurred_at": nodes.get("tool_requested"),
                    "call_id": call["call_id"],
                    "tool_name": call["tool_name"],
                    "arguments_text": call["arguments"],
                }
            )
            result: dict[str, Any] = {
                "kind": "tool_result",
                "turn_id": tid,
                "occurred_at": nodes.get("tool_returned"),
                "call_id": call["call_id"],
                "tool_name": call["tool_name"],
            }
            if call["error_code"] is not None:
                result.update(status="error", error_code=call["error_code"])
            else:
                result.update(status="ok", output_text=self._output(call["result"]))
            items.append(result)
        if delivery["reply_message_id"] is not None and delivery["reply_text"] is not None:
            items.append(
                {
                    "kind": "message",
                    "turn_id": tid,
                    "occurred_at": nodes.get("turn_completed"),
                    "message_id": delivery["reply_message_id"],
                    "role": "assistant",
                    "text": delivery["reply_text"],
                    "applied_members": applied,
                }
            )

    @staticmethod
    def _output(raw: str | None) -> str:
        """把已编码的工具返回值转为规范文本，过长时显式截断。"""
        if raw is None:
            return ""
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        text = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        )
        return _bounded(text)[0]

    @staticmethod
    def _applied(
        members: list[dict[str, Any]], versions: dict[tuple[str, str], StoredVersion]
    ) -> list[dict[str, str]]:
        """将冻结成员精确映射到权威版本，无法归属的成员不猜测。"""
        resolved: dict[tuple[str, str], dict[str, str]] = {}
        for member in members:
            if not isinstance(member, dict):
                continue
            axes = member.get("axes")
            if isinstance(axes, dict) and not (axes.get("visible") or axes.get("bind")):
                continue
            package = f"{member.get('namespace')}.{member.get('name')}"
            version = versions.get((package, member.get("version")))
            name = member.get("member")
            if version is None or not isinstance(name, str):
                continue
            resolved[(version.version_id, name)] = {
                "ability_version_id": version.version_id,
                "digest": version.digest,
                "member": name,
            }
        return [resolved[key] for key in sorted(resolved)]
