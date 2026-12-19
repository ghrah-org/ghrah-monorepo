"""在同一 Subject 主库完成创建受理和登记。远端调用不进入事务。"""

import json
import sqlite3
from dataclasses import replace
from uuid import uuid4

from ...entity.agent_assembly import CorePayload
from ...entity.common import SubjectError
from ...entity.creation import Accepted, CoreReceipt, CreationError, CreationInput, Intent
from ...entity.project_agents import (
    ProjectAgent,
    ProjectAgentCreateInputDTO,
    ProjectAgentCreateOutputDTO,
)
from ...projects import require_project
from ...routing.template_models import decode, encode
from ...service.project_agents.assembly import assemble, identity
from ...storage import transaction
from ...validation import request_key, resource_id, text
from .template_reader import SQLiteTemplateReader

RELATIONS = """SELECT a.agent_id,a.project_id,a.template_id,a.template_revision,
       a.name,a.description,a.revision,a.archived,
       CASE d.finished WHEN 0 THEN 'deleting' WHEN 1 THEN 'deleted' END AS deletion_state
    FROM project_agents a LEFT JOIN agent_deletions d USING (agent_id)"""


def relation(row: sqlite3.Row) -> ProjectAgent:
    """只投影公开关系字段，排除内部存储列。"""
    return ProjectAgent(
        row["agent_id"],
        row["project_id"],
        row["template_id"],
        row["template_revision"],
        row["name"],
        row["description"],
        row["revision"],
        bool(row["archived"]),
        row["deletion_state"],
    )


def _serialized(body: CreationInput) -> str:
    return json.dumps(encode(body), ensure_ascii=False, sort_keys=True)


def _pending() -> SubjectError:
    return SubjectError("CREATION_PENDING", "创建回执与原意图或关系不符，请核对原请求")


def _load(row: sqlite3.Row) -> Intent:
    try:
        payload = decode(CorePayload, json.loads(row["payload"]))
        body = decode(CreationInput, json.loads(row["input"]))
        resource_id(payload.request_id)
        resource_id(body.project_id)
        resource_id(body.template_id)
    except (ValueError, TypeError, RecursionError) as exc:
        raise _pending() from exc
    if (
        payload.request_id != row["core_request_id"]
        or payload.abilities != body.abilities
        or not set(payload.abilities).issubset(payload.visible_abilities)
        or payload.name != f"agent-{payload.request_id}"
    ):
        raise _pending()
    return Intent(row["principal"], row["request_id"], body, payload)


class SQLiteCreationStore:
    """沿用历史列和 JSON 编码，不改写已保存载荷。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        self._templates = SQLiteTemplateReader(db)

    def _current(self, body: CreationInput, agent_id: str) -> ProjectAgent:
        row = self._db.execute(
            RELATIONS + " WHERE a.agent_id=?", (resource_id(agent_id),)
        ).fetchone()
        if row is None or (row["project_id"], row["template_id"], row["template_revision"]) != (
            body.project_id,
            body.template_id,
            body.template_revision,
        ):
            raise _pending()
        return relation(row)

    def accept(
        self, principal: str, request: ProjectAgentCreateInputDTO, *, allow_new: bool = True
    ) -> Accepted:
        """先按主体和客户号识别旧意图。只有首次请求读取精确模板正文。"""
        key = principal, request_key(request.request_id)
        resource_id(request.project_id)
        resource_id(request.template_id)
        if not 0 < request.template_revision <= 2**53 - 1 or len(request.abilities or ()) > 300:
            raise SubjectError("INVALID_ARGUMENT", "模板修订或成员数量无效")
        request = replace(
            request,
            name=text(request.name, 160),
            description=text(request.description, 1600, empty=True),
        )
        with transaction(self._db):
            old = self._db.execute(
                """SELECT principal,request_id,input,core_request_id,payload,agent_id
                FROM agent_creations WHERE principal=? AND request_id=?""",
                key,
            ).fetchone()
            if old:
                intent = _load(old)
                if old["input"] != _serialized(identity(request, intent.payload.visible_abilities)):
                    raise SubjectError("IDEMPOTENCY_CONFLICT", "请求编号已用于不同创建参数")
                current = (
                    self._current(intent.identity, old["agent_id"])
                    if old["agent_id"] is not None
                    else None
                )
                return Accepted(intent, False, current)
            if not allow_new:
                raise SubjectError("CREATION_PAUSED", "项目 Agent 创建已暂停，未受理新请求")
            require_project(self._db, request.project_id, writable=True)
            snapshot = self._templates.detail(request.template_id, request.template_revision)
            if snapshot is None:
                raise SubjectError("NOT_FOUND", "模板或修订不存在")
            if snapshot.archived_at is not None:
                raise SubjectError("TEMPLATE_ARCHIVED", "请先启用模板再创建 Agent")
            body, payload = assemble(request, snapshot, uuid4().hex)
            self._db.execute(
                """INSERT INTO agent_creations
                (principal,request_id,input,core_request_id,payload) VALUES (?,?,?,?,?)""",
                (
                    *key,
                    _serialized(body),
                    payload.request_id,
                    json.dumps(encode(payload), ensure_ascii=False),
                ),
            )
            return Accepted(Intent(*key, body, payload), True)

    def pending_keys(self, after: str | None, limit: int) -> tuple[str, ...]:
        """按唯一内部请求号续读未登记键，避免在远端等待期间保留游标。"""
        try:
            rows = self._db.execute(
                """SELECT core_request_id FROM agent_creations
                    WHERE agent_id IS NULL AND core_request_id > ?
                    ORDER BY core_request_id LIMIT ?""",
                (after or "", limit),
            )
            return tuple(row[0] for row in rows)
        except sqlite3.Error as exc:
            raise SubjectError("STORAGE_UNAVAILABLE", "创建队列暂不可读") from exc

    def load_pending(self, key: str) -> Intent | None:
        """按键单独解码，略过已由前台完成的意图。"""
        try:
            row = self._db.execute(
                """SELECT principal,request_id,input,core_request_id,payload
                    FROM agent_creations WHERE core_request_id=? AND agent_id IS NULL""",
                (key,),
            ).fetchone()
        except sqlite3.Error as exc:
            raise SubjectError("STORAGE_UNAVAILABLE", "创建意图暂不可读") from exc
        return _load(row) if row else None

    def _check(self, intent: Intent, *, dispatch: bool) -> str | None:
        body = intent.identity
        row = self._db.execute(
            """SELECT c.principal,c.request_id,c.input,c.core_request_id,c.payload,c.agent_id,
            p.archived,t.archived_at FROM agent_creations c
            JOIN projects p ON p.project_id=?
            JOIN agent_templates t ON t.template_id=? AND t.revision=?
            WHERE c.principal=? AND c.request_id=? AND c.core_request_id=?""",
            (
                body.project_id,
                body.template_id,
                body.template_revision,
                intent.principal,
                intent.request_id,
                intent.payload.request_id,
            ),
        ).fetchone()
        if row is None or _load(row) != intent:
            raise _pending()
        if dispatch and (
            row["archived"] or row["archived_at"] is not None or row["agent_id"] is not None
        ):
            raise SubjectError(
                "CREATION_PENDING", "项目或模板已归档，或关系已变化，停止派发并保留原意图"
            )
        return row["agent_id"]

    def check_dispatch(self, intent: Intent) -> None:
        """单条查询核对派发条件，不占用跨组件锁。"""
        try:
            self._check(intent, dispatch=True)
        except sqlite3.Error as exc:
            raise SubjectError("CREATION_PENDING", "无法核对派发条件，已停止派发") from exc

    def register(self, intent: Intent, receipt: CoreReceipt) -> ProjectAgentCreateOutputDTO:
        """已派发且成功的原请求允许在归档后补登，不恢复项目或启动实例。"""
        if receipt.request_id != intent.payload.request_id:
            raise _pending()
        try:
            agent = resource_id(receipt.agent_id)
        except SubjectError as exc:
            raise _pending() from exc
        body = intent.identity
        try:
            with transaction(self._db):
                existing = self._check(intent, dispatch=False)
                if existing is not None:
                    if existing != agent:
                        raise _pending()
                    return ProjectAgentCreateOutputDTO(self._current(body, agent), False)
                if self._db.execute(
                    """SELECT 1 FROM project_agents WHERE agent_id=?
                    UNION ALL SELECT 1 FROM agent_deletions WHERE agent_id=?""",
                    (agent, agent),
                ).fetchone():
                    raise _pending()
                self._db.execute(
                    """INSERT INTO project_agents
                    (agent_id,project_id,template_id,template_revision,name,description)
                    VALUES (?,?,?,?,?,?)""",
                    (
                        agent,
                        body.project_id,
                        body.template_id,
                        body.template_revision,
                        body.name,
                        body.description,
                    ),
                )
                result = self._db.execute(
                    """UPDATE agent_creations SET agent_id=?
                    WHERE principal=? AND request_id=? AND core_request_id=?
                    AND agent_id IS NULL""",
                    (agent, intent.principal, intent.request_id, receipt.request_id),
                )
                if result.rowcount != 1:
                    raise _pending()
                return ProjectAgentCreateOutputDTO(self._current(body, agent), True)
        except sqlite3.Error as exc:
            raise CreationError(
                "CREATION_PENDING", "登记结果待确认，请保留原请求", "UNKNOWN"
            ) from exc
