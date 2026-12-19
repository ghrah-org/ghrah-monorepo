"""创建记录与项目关系的 SQLite 存储。只提供快照读、条件写和短事务。"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from ...entity.agent_assembly import CorePayload
from ...entity.common import StorageError, SubjectError
from ...entity.creation import CreationInput, CreationState, Intent, StoredIntent
from ...entity.identifiers import resource_id
from ...entity.project_agents import ProjectAgent
from ...entity.template_config import TemplateDetail
from ...projects import require_project
from ...serialization import encode, strict_decode
from ...storage import transaction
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
        payload = strict_decode(CorePayload, json.loads(row["payload"]))
        body = strict_decode(CreationInput, json.loads(row["input"]))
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

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """同一连接上加写锁并原子提交或回滚，转换存储异常。"""
        try:
            with transaction(self._db):
                yield
        except sqlite3.Error as exc:
            raise StorageError("创建记录事务失败") from exc

    def relation(self, agent_id: str) -> ProjectAgent | None:
        """投影指定身份的当前关系，含删除进度。"""
        row = self._db.execute(RELATIONS + " WHERE a.agent_id=?", (agent_id,)).fetchone()
        return relation(row) if row else None

    def find(self, principal: str, request_id: str) -> StoredIntent | None:
        """按主体与客户号读取原意图，保留原始输入能否按历史规则重编码的证据。"""
        row = self._db.execute(
            """SELECT principal,request_id,input,core_request_id,payload,agent_id
            FROM agent_creations WHERE principal=? AND request_id=?""",
            (principal, request_id),
        ).fetchone()
        if row is None:
            return None
        intent = _load(row)
        return StoredIntent(intent, row["agent_id"], row["input"] == _serialized(intent.identity))

    def project_archived(self, project_id: str) -> bool:
        """读取存在的项目状态，不在此决定是否允许写入。"""
        return require_project(self._db, project_id)["archived"]

    def template(self, template_id: str, revision: int) -> TemplateDetail | None:
        """读取指定修订。"""
        return self._templates.detail(template_id, revision)

    def insert(self, intent: Intent) -> None:
        """沿用原列、排序和空值省略规则。"""
        result = self._db.execute(
            """INSERT INTO agent_creations
            (principal,request_id,input,core_request_id,payload) VALUES (?,?,?,?,?)""",
            (
                intent.principal,
                intent.request_id,
                _serialized(intent.identity),
                intent.payload.request_id,
                json.dumps(encode(intent.payload), ensure_ascii=False),
            ),
        )
        if result.rowcount != 1:
            raise StorageError("创建意图未保存")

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

    def state(self, intent: Intent) -> CreationState | None:
        """以同一条查询读取归档、登记与持久载荷快照。"""
        try:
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
        except sqlite3.Error as exc:
            raise StorageError("创建状态暂不可读") from exc
        if row is None:
            return None
        return CreationState(
            _load(row), row["agent_id"], bool(row["archived"]), row["archived_at"] is not None
        )

    def occupied(self, agent_id: str) -> bool:
        """查询关系或删除记录是否已占用身份。"""
        return (
            self._db.execute(
                """SELECT 1 FROM project_agents WHERE agent_id=?
            UNION ALL SELECT 1 FROM agent_deletions WHERE agent_id=?""",
                (agent_id, agent_id),
            ).fetchone()
            is not None
        )

    def attach(self, intent: Intent, agent_id: str) -> None:
        """插入项目关系并按原号条件回填，行数不符令整个事务回滚。"""
        body = intent.identity
        self._db.execute(
            """INSERT INTO project_agents
            (agent_id,project_id,template_id,template_revision,name,description)
            VALUES (?,?,?,?,?,?)""",
            (
                agent_id,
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
            (agent_id, intent.principal, intent.request_id, intent.payload.request_id),
        )
        if result.rowcount != 1:
            raise _pending()
