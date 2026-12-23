"""质检应用服务：动作校验、持久化入口、视图与分页。"""

from __future__ import annotations

import base64
import binascii
import json
import sqlite3

from .contracts import (
    QualityError,
    cancel_request,
    filter_digest,
    get_request,
    list_request,
    require_object,
    submit_request,
)
from .domain.policies import POLICIES, POLICY_BY_ID, get_policy
from .domain.report import report_content_digest
from .ports import AdvisorGateway, Clock, IdStore, SnapshotReader
from .runtime.store import QualityStore, utc_timestamp


def _cursor_encode(created_at: str, inspection_id: str, digest: str) -> str:
    payload = json.dumps(
        {"v": 1, "c": created_at, "i": inspection_id, "f": digest},
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _cursor_decode(cursor: str, digest: str) -> tuple[str, str]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        if (
            not isinstance(payload, dict)
            or payload.get("v") != 1
            or payload.get("f") != digest
            or not isinstance(payload.get("c"), str)
            or not isinstance(payload.get("i"), str)
        ):
            raise ValueError
        return payload["c"], payload["i"]
    except (ValueError, TypeError, binascii.Error, UnicodeError) as exc:
        raise QualityError("INVALID_CURSOR", "分页游标无效或与当前过滤条件不匹配") from exc


class InspectionService:
    """拥有检查提交、读取、取消和策略目录的同步动作。"""

    def __init__(
        self,
        store: QualityStore,
        clock: Clock,
        ids: IdStore,
        snapshots: SnapshotReader | None = None,
        *,
        advisors: AdvisorGateway | None = None,
    ):
        self.store = store
        self.clock = clock
        self.ids = ids
        self.snapshots = snapshots
        self.advisors = advisors

    def dispatch(self, action: str, payload: object) -> dict[str, object]:
        """按动作名分发；未知动作与业务拒绝都使用稳定错误码。"""
        handlers = {
            "inspection_submit": self.submit,
            "inspection_get": self.get,
            "inspection_list": self.list,
            "inspection_cancel": self.cancel,
            "policy_list": self.policies,
        }
        handler = handlers.get(action)
        if handler is None:
            raise QualityError("UNKNOWN_ACTION", "未知质检动作")
        try:
            return handler(payload)
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise QualityError("BUSY", "质检数据库暂忙，请稍后重试") from exc
            raise

    def policies(self, payload: object) -> dict[str, object]:
        """返回代码内置策略目录。"""
        require_object(payload, frozenset())
        return {"items": [policy.catalog_item() for policy in POLICIES]}

    def submit(self, payload: object) -> dict[str, object]:
        """校验并持久化检查；不在同步路径打开快照或运行规则。"""
        key, subject, policy_id, digest = submit_request(payload)
        policy = get_policy(policy_id)
        if policy is None:
            raise QualityError("POLICY_NOT_FOUND", "请求的检查策略不存在")
        if policy.advisor_required and self.advisors is None:
            raise QualityError(
                "DEPENDENCY_UNAVAILABLE",
                "所选策略需要受管文本顾问，当前实例尚未接入该执行端口",
            )
        now = self.clock.now()
        row, created = self.store.submit(
            inspection_id=self.ids.new_id(),
            idempotency_key=key,
            request_digest=digest,
            subject=subject,
            policy_id=policy.policy_id,
            policy_version=policy.version,
            policy_digest=policy.policy_digest,
            rules_digest=policy.rules_digest,
            now=now,
        )
        return {
            "inspection_id": row["id"],
            "status": row["status"],
            "created": created,
        }

    def _view(self, row: dict[str, object]) -> dict[str, object]:
        now_text = utc_timestamp(self.clock.now())
        report_row = self.store.get_report(row["id"]) if row["status"] == "succeeded" else None
        report = json.loads(report_row["report_json"]) if report_row is not None else None
        policy = POLICY_BY_ID.get(str(row["policy_id"]))
        required = bool(policy and policy.advisor_required)
        if report is not None:
            advisor_status = report["advisor"]["status"]
            usage = report["advisor"].get("usage")
        else:
            advisor_status = "pending" if required else "not_required"
            usage = None
        validity = None
        if report_row is not None:
            validity = "expired" if now_text >= report_row["expires_at"] else "fresh"
        error = json.loads(row["error_json"]) if row["error_json"] else None
        return {
            "inspection_id": row["id"],
            "revision": row["revision"],
            "subject": {
                "kind": row["subject_kind"],
                "id": row["subject_id"],
                "digest": row["subject_digest"],
            },
            "policy": {
                "id": row["policy_id"],
                "version": row["policy_version"],
                "policy_digest": row["policy_digest"],
                "rules_digest": row["rules_digest"],
            },
            "status": row["status"],
            "stage": row["stage"],
            "verdict": row["verdict"],
            "cancel_requested": bool(row["cancel_requested"]),
            "validity": validity,
            "error": error,
            "report": report,
            "advisor": {"required": required, "status": advisor_status, "usage": usage},
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get(self, payload: object) -> dict[str, object]:
        """读取检查视图并校验报告完整性与冗余字段。"""
        inspection_id = get_request(payload)
        row = self.store.get_inspection(inspection_id)
        if row is None:
            raise QualityError("NOT_FOUND", "检查不存在")
        view = self._view(row)
        report = view["report"]
        if isinstance(report, dict):
            stored_digest = self.store.get_report(inspection_id)["report_digest"]
            if (
                report.get("verdict") != view["verdict"]
                or report.get("inspection_id") != inspection_id
                or report.get("report_digest") != stored_digest
                or report_content_digest(report) != stored_digest
            ):
                raise QualityError("REPORT_CORRUPT", "持久化报告与检查索引或内容摘要不一致")
        return view

    def list(self, payload: object) -> dict[str, object]:
        """按过滤条件分页返回摘要，不携带完整报告。"""
        filters = list_request(payload)
        limit = int(filters["limit"])
        digest = filter_digest(filters)
        cursor = filters["cursor"]
        decoded = _cursor_decode(cursor, digest) if cursor is not None else None
        rows = self.store.list_inspections(
            limit=limit,
            cursor=decoded,
            status=filters["status"],
            verdict=filters["verdict"],
            policy_id=filters["policy_id"],
            subject_id=filters["subject_id"],
        )
        has_more = len(rows) > limit
        rows = rows[:limit]
        items = []
        for row in rows:
            view = self._view(row)
            items.append(
                {
                    "id": view["inspection_id"],
                    "subject": view["subject"],
                    "policy": {"id": view["policy"]["id"]},
                    "status": view["status"],
                    "verdict": view["verdict"],
                    "validity": view["validity"],
                    "created_at": view["created_at"],
                    "updated_at": view["updated_at"],
                    "advisor": {"status": view["advisor"]["status"]},
                }
            )
        next_cursor = (
            _cursor_encode(str(rows[-1]["created_at"]), str(rows[-1]["id"]), digest)
            if has_more and rows
            else None
        )
        return {"items": items, "next_cursor": next_cursor}

    def cancel(self, payload: object) -> dict[str, object]:
        """记录取消意图并返回当前视图。"""
        inspection_id, revision, key, digest = cancel_request(payload)
        try:
            row, _ = self.store.cancel(
                inspection_id=inspection_id,
                expected_revision=revision,
                idempotency_key=key,
                request_digest=digest,
                now=self.clock.now(),
            )
        except QualityError as exc:
            if exc.code == "ALREADY_TERMINAL":
                raise QualityError("ALREADY_TERMINAL", exc.message, details=exc.details) from exc
            raise
        return self._view(row)
