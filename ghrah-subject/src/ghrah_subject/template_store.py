"""实例级 Agent 模板的单表快照、归档及分页读面。"""

import json
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import ValidationError

from .storage import SubjectError, Write, once, transaction
from .template_models import (
    TEMPLATE_FORMAT,
    AgentTemplateConfig,
    AgentTemplateCreateRequest,
    AgentTemplateUpdateRequest,
)
from .validation import PAGE_SIZE, page, request_key, resource_id, revision, revision_number, text

_COLUMNS = (
    "metadata",
    "model",
    "prompt",
    "context_policy",
    "available_members",
    "permission_request",
    "path_request",
)
_REPLACE_GROUPS = _COLUMNS[1:]
_SELECT = """
SELECT template_id, revision, is_latest, format, metadata, model, prompt,
       context_policy, available_members, permission_request, path_request,
       reference_count, created_at, updated_at, archived_at
FROM agent_templates
"""


def _encoded(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _view(row: sqlite3.Row, *, summary: bool = False) -> dict:
    config = AgentTemplateConfig.model_validate(
        {column: json.loads(row[column]) for column in _COLUMNS}
    )
    document = config.document()
    if summary:
        document["metadata"] = {
            key: document["metadata"][key]
            for key in ("namespace", "name", "title", "tags", "deprecated")
        }
    return {
        "format": row["format"],
        "template_id": row["template_id"],
        "revision": row["revision"],
        "is_latest": bool(row["is_latest"]),
        **document,
        "reference_count": row["reference_count"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "archived_at": row["archived_at"],
    }


def _validated[
    Model: (AgentTemplateConfig, AgentTemplateCreateRequest, AgentTemplateUpdateRequest)
](model: type[Model], source: dict) -> Model:
    try:
        return model.model_validate(source)
    except ValidationError as exc:
        if any(error["type"] == "template_version_conflict" for error in exc.errors()):
            raise SubjectError(
                "TEMPLATE_VERSION_CONFLICT", "同一能力包在模板中只能使用一个版本"
            ) from exc
        raise SubjectError("INVALID_ARGUMENT", "模板身份或配置无效") from exc
    except (UnicodeError, TypeError, ValueError) as exc:
        raise SubjectError("INVALID_ARGUMENT", "模板身份或配置无效") from exc


def _create_config(request: AgentTemplateCreateRequest) -> AgentTemplateConfig:
    source: dict = {"metadata": request.metadata}
    for group in _REPLACE_GROUPS:
        value = getattr(request, group)
        if value is None:
            value = [] if group in {"available_members", "path_request"} else {}
        source[group] = value
    return _validated(AgentTemplateConfig, source)


class Templates:
    """使用 Subject 现有连接管理模板修订与归档。"""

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
            _SELECT
            + """
            WHERE template_id = ?
              AND revision = coalesce(?, (
                  SELECT max(revision) FROM agent_templates WHERE template_id = ?
              ))
            """,
            (template_id, revision, template_id),
        ).fetchone()
        if row is None:
            raise SubjectError("NOT_FOUND", "模板或修订不存在")
        return _view(row)

    def members(self, *, template_id: str, revision: int | None = None) -> dict:
        """查询当前或指定历史修订的可用成员，不返回模板提示词与策略配置。"""
        record = self.get(template_id=template_id, revision=revision)
        return {
            "template_id": record["template_id"],
            "revision": record["revision"],
            "is_latest": record["is_latest"],
            "available_members": record["available_members"],
        }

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
                """
                SELECT json_extract(metadata, '$.namespace'),
                       json_extract(metadata, '$.name')
                FROM agent_templates WHERE template_id = ? ORDER BY revision DESC LIMIT 1
                """,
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
            WHERE ((json_extract(metadata, '$.namespace'), json_extract(metadata, '$.name'))
                       > (?, ?)
                   OR ((json_extract(metadata, '$.namespace'), json_extract(metadata, '$.name'))
                       = (?, ?) AND revision < ?))
              AND (? IS NULL OR template_id = ?)
              AND (? OR archived_at IS NULL)
              AND (? OR is_latest = 1)
              AND (? = ''
                   OR instr(lower(json_extract(metadata, '$.namespace') || '.'
                                  || json_extract(metadata, '$.name')), ?) > 0
                   OR instr(lower(coalesce(json_extract(metadata, '$.title'), '')), ?) > 0
                   OR EXISTS (SELECT 1 FROM json_each(metadata, '$.tags')
                              WHERE instr(lower(value), ?) > 0))
            ORDER BY json_extract(metadata, '$.namespace'),
                     json_extract(metadata, '$.name'), revision DESC LIMIT ?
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
        """校验七组配置并新建模板修订 1，重试返回首次创建结果。"""
        request_key(request_id)
        if not isinstance(config, dict):
            raise SubjectError("INVALID_ARGUMENT", "模板配置无效")
        request = _validated(AgentTemplateCreateRequest, config)
        snapshot = _create_config(request)

        def create() -> dict:
            metadata = snapshot.metadata
            existing = self._db.execute(
                """
                SELECT 1 FROM agent_templates
                WHERE json_extract(metadata, '$.namespace') = ?
                  AND json_extract(metadata, '$.name') = ? LIMIT 1
                """,
                (metadata.namespace, metadata.name),
            ).fetchone()
            if existing is not None:
                raise SubjectError("CONFLICT", "同一命名空间下已有此模板名称")
            template_id = uuid4().hex
            try:
                return self._insert(template_id, 1, snapshot)
            except sqlite3.IntegrityError as exc:
                raise SubjectError("CONFLICT", "同一命名空间下已有此模板名称") from exc

        return once(
            self._db,
            principal,
            "template_create",
            request_id,
            request.model_dump(mode="json"),
            create,
        )

    def _insert(
        self,
        template_id: str,
        number: int,
        config: AgentTemplateConfig,
        *,
        created_at: str | None = None,
        updated_at: str | None = None,
    ) -> dict:
        document = config.document()
        now = _now()
        created = created_at or now
        updated = updated_at or now
        self._db.execute(
            """
            INSERT INTO agent_templates
                (template_id, revision, is_latest, format, metadata, model, prompt,
                 context_policy, available_members, permission_request, path_request,
                 reference_count, created_at, updated_at, archived_at)
            VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, NULL)
            """,
            (
                template_id,
                number,
                TEMPLATE_FORMAT,
                *(_encoded(document[column]) for column in _COLUMNS),
                created,
                updated,
            ),
        )
        return self.get(template_id=template_id)

    def update(self, *, template_id: str, expected_revision: int, config: dict) -> Write:
        """核对最新修订后写入新快照，旧行降为历史并保留原有引用计数。"""
        with transaction(self._db):
            latest = self.get(template_id=template_id)
            revision(expected_revision, latest["revision"])
            if latest["archived_at"]:
                raise SubjectError("CONFLICT", "模板已归档")
            if not isinstance(config, dict):
                raise SubjectError("INVALID_ARGUMENT", "模板配置无效")
            patch = _validated(AgentTemplateUpdateRequest, config)
            document = {column: latest[column] for column in _COLUMNS}
            metadata = dict(document["metadata"])
            for name in ("title", "description", "tags", "icon", "deprecated"):
                value = getattr(patch, name)
                if value is not None:
                    metadata[name] = value
            document["metadata"] = metadata
            for group in _REPLACE_GROUPS:
                value = getattr(patch, group)
                if value is not None:
                    document[group] = (
                        [item.model_dump(mode="json") for item in value]
                        if isinstance(value, list)
                        else value.model_dump(mode="json")
                    )
            snapshot = _validated(AgentTemplateConfig, document)
            number = expected_revision + 1
            now = _now()
            self._db.execute(
                """
                UPDATE agent_templates SET is_latest = 0, updated_at = ?
                WHERE template_id = ? AND revision = ?
                """,
                (now, template_id, expected_revision),
            )
            return Write(
                self._insert(
                    template_id,
                    number,
                    snapshot,
                    created_at=latest["created_at"],
                    updated_at=now,
                ),
                True,
            )

    def archive(self, *, template_id: str, expected_revision: int) -> Write:
        """归档整份模板，所有历史修订保持可读。"""
        with transaction(self._db):
            latest = self.get(template_id=template_id)
            revision(expected_revision, latest["revision"])
            if latest["archived_at"]:
                return Write(latest, False)
            now = _now()
            self._db.execute(
                "UPDATE agent_templates SET archived_at = ?, updated_at = ? WHERE template_id = ?",
                (now, now, template_id),
            )
            return Write(self.get(template_id=template_id), True)
