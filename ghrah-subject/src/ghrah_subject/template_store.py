"""实例级 Agent 模板的修订、归档及分页读面。"""

import json
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import ValidationError

from .storage import SubjectError, Write, once, transaction
from .template_models import AbilityReference, TemplateContent, TemplateCreate
from .validation import PAGE_SIZE, page, request_key, resource_id, revision, revision_number, text

_SELECT = """
SELECT t.template_id, t.namespace, t.name, t.latest_revision, t.archived_at,
       r.revision, r.config, r.created_at
FROM agent_templates AS t JOIN agent_template_revisions AS r USING (template_id)
"""


def _view(row: sqlite3.Row, *, summary: bool = False) -> dict:
    config = json.loads(row["config"])
    if summary:
        config = {key: config[key] for key in ("title", "tags", "deprecated")}
    else:
        config["abilities"] = [
            AbilityReference.model_validate(item).model_dump() for item in config["abilities"]
        ]
    return {
        "template_id": row["template_id"],
        "namespace": row["namespace"],
        "name": row["name"],
        "revision": row["revision"],
        "is_latest": row["revision"] == row["latest_revision"],
        "created_at": row["created_at"],
        "archived_at": row["archived_at"],
        **config,
    }


def _validated(model: type[TemplateContent], source: dict) -> TemplateContent:
    try:
        return model.model_validate(source)
    except (ValidationError, UnicodeError) as exc:
        raise SubjectError("INVALID_ARGUMENT", "模板身份或配置无效") from exc


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Templates:
    """使用 Subject 现有连接和写事务管理模板。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def get(self, *, template_id: str, revision: int | None = None) -> dict:
        """读取当前或指定历史修订，包括已归档模板。"""
        resource_id(template_id)
        if revision is not None:
            revision_number(revision)
            if revision > 2**53 - 1:
                raise SubjectError("INVALID_ARGUMENT", "修订无效")
        row = self._db.execute(
            _SELECT + " WHERE t.template_id = ? AND r.revision = coalesce(?, t.latest_revision)",
            (template_id, revision),
        ).fetchone()
        if row is None:
            raise SubjectError("NOT_FOUND", "模板或修订不存在")
        return _view(row)

    def list(
        self,
        *,
        cursor: dict | None = None,
        include_archived: bool = False,
        include_history: bool = False,
        query: str = "",
        template_id: str | None = None,
    ) -> dict:
        """按身份和修订分页，先应用搜索及归档筛选。"""
        if type(include_archived) is not bool or type(include_history) is not bool:
            raise SubjectError("INVALID_ARGUMENT", "模板筛选参数无效")
        namespace, name, before = "", "", 0
        if cursor is not None:
            if not isinstance(cursor, dict) or cursor.keys() != {"template_id", "revision"}:
                raise SubjectError("INVALID_ARGUMENT", "模板游标无效")
            identity = self._db.execute(
                "SELECT namespace, name FROM agent_templates WHERE template_id = ?",
                (resource_id(cursor["template_id"]),),
            ).fetchone()
            if identity is None:
                raise SubjectError("INVALID_ARGUMENT", "模板游标无效")
            namespace, name = identity
            before = cursor["revision"]
            revision_number(before)
            if before > 2**53 - 1:
                raise SubjectError("INVALID_ARGUMENT", "模板游标无效")
        if template_id is not None:
            self.get(template_id=template_id)
        needle = text(query, 192, empty=True).lower()
        rows = self._db.execute(
            _SELECT
            + """
            WHERE ((t.namespace, t.name) > (?, ?)
                   OR ((t.namespace, t.name) = (?, ?) AND r.revision < ?))
              AND (? IS NULL OR t.template_id = ?)
              AND (? OR t.archived_at IS NULL)
              AND (? OR r.revision = t.latest_revision)
              AND (? = '' OR instr(lower(t.namespace || '.' || t.name), ?) > 0
                   OR instr(lower(json_extract(r.config, '$.title')), ?) > 0
                   OR EXISTS (SELECT 1 FROM json_each(r.config, '$.tags')
                              WHERE instr(lower(value), ?) > 0))
            ORDER BY t.namespace, t.name, r.revision DESC LIMIT ?
            """,
            (
                namespace,
                name,
                namespace,
                name,
                before,
                template_id,
                template_id,
                include_archived,
                include_history,
                needle,
                needle,
                needle,
                needle,
                PAGE_SIZE + 1,
            ),
        )
        items = []
        for row in rows:
            item = _view(row, summary=True)
            item["cursor"] = {"template_id": row["template_id"], "revision": row["revision"]}
            items.append(item)
        result = page(items, PAGE_SIZE, "cursor")
        for item in result["items"]:
            del item["cursor"]
        return result

    def revisions(self, *, template_id: str, cursor: dict | None = None) -> dict:
        """列出指定模板的历史修订。"""
        return self.list(
            template_id=template_id, cursor=cursor, include_archived=True, include_history=True
        )

    def create(self, principal: str, *, request_id: str, config: dict) -> Write:
        """新建模板及首个修订，重试返回同一次创建的结果。"""
        request_key(request_id)
        validated = _validated(TemplateCreate, config)
        assert isinstance(validated, TemplateCreate)
        payload = validated.model_dump(exclude={"namespace", "name"})

        def create() -> dict:
            template_id = uuid4().hex
            try:
                self._db.execute(
                    "INSERT INTO agent_templates VALUES (?, ?, ?, 1, NULL)",
                    (template_id, validated.namespace, validated.name),
                )
            except sqlite3.IntegrityError as exc:
                raise SubjectError("CONFLICT", "同一命名空间下已有此模板名称") from exc
            return self._insert(template_id, 1, payload)

        return once(
            self._db, principal, "template_create", request_id, validated.model_dump(), create
        )

    def _insert(self, template_id: str, number: int, config: dict) -> dict:
        self._db.execute(
            "INSERT INTO agent_template_revisions VALUES (?, ?, ?, ?)",
            (template_id, number, json.dumps(config, ensure_ascii=False), _now()),
        )
        return self.get(template_id=template_id)

    def update(self, *, template_id: str, expected_revision: int, config: dict) -> Write:
        """核对最新修订后写入新快照，身份与历史保持可读。"""
        with transaction(self._db):
            latest = self.get(template_id=template_id)
            revision(expected_revision, latest["revision"])
            if latest["archived_at"]:
                raise SubjectError("CONFLICT", "模板已归档")
            content = {key: latest[key] for key in TemplateContent.model_fields}
            if not isinstance(config, dict):
                raise SubjectError("INVALID_ARGUMENT", "模板配置无效")
            snapshot = _validated(TemplateContent, {**content, **config})
            number = expected_revision + 1
            self._db.execute(
                "UPDATE agent_templates SET latest_revision = ? WHERE template_id = ?",
                (number, template_id),
            )
            return Write(self._insert(template_id, number, snapshot.model_dump()), True)

    def archive(self, *, template_id: str, expected_revision: int) -> Write:
        """归档整份模板并保留所有快照。"""
        with transaction(self._db):
            latest = self.get(template_id=template_id)
            revision(expected_revision, latest["revision"])
            if latest["archived_at"]:
                return Write(latest, False)
            self._db.execute(
                "UPDATE agent_templates SET archived_at = ? WHERE template_id = ?",
                (_now(), template_id),
            )
            return Write(self.get(template_id=template_id), True)
