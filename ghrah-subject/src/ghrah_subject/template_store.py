"""实例级 Agent 模板的单表快照、归档及分页读面。"""

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import ValidationError

from .adapters.persistence.template_codec import COLUMNS as _COLUMNS
from .adapters.persistence.template_reader import SQLiteTemplateReader
from .entity.persistence import TemplateCursor, TemplateFilter
from .routing.dispatch import encode
from .service.templates.queries import TemplateQueries
from .storage import SubjectError, Write, once, transaction
from .template_models import (
    TEMPLATE_FORMAT,
    AgentTemplateConfig,
    AgentTemplateCreateRequest,
    AgentTemplateUpdateRequest,
)
from .validation import request_key, revision

_REPLACE_GROUPS = _COLUMNS[1:]


def _encoded(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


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


def _cursor(cursor: dict | None) -> TemplateCursor | None:
    if cursor is not None and (
        not isinstance(cursor, dict) or cursor.keys() != {"template_id", "revision"}
    ):
        raise SubjectError("INVALID_ARGUMENT", "模板游标无效")
    return TemplateCursor(**cursor) if cursor else None


class Templates:
    """使用 Subject 现有连接管理模板修订与归档。"""

    def __init__(
        self, db: sqlite3.Connection, *, check_write: Callable[[dict], None] | None = None
    ) -> None:
        self._db = db
        self._check_write = check_write

        self.queries = TemplateQueries(SQLiteTemplateReader(db))

    def get(self, *, template_id: str, revision: int | None = None) -> dict:
        """旧写路径仍需当前修订，读实现与公开查询共享。"""
        return encode(self.queries.get(template_id, revision))

    def members(self, *, template_id: str, revision: int | None = None) -> dict:
        """兼容直接调用方。"""
        return encode(self.queries.members(template_id, revision))

    def list(
        self,
        *,
        cursor: dict | None = None,
        include_archived: bool = False,
        include_history: bool = False,
        query: str = "",
        template_id: str | None = None,
    ) -> dict:
        """直接调用也经过相同的只读服务。"""
        return encode(
            self.queries.list(
                TemplateFilter(
                    _cursor(cursor),
                    include_archived,
                    include_history,
                    query,
                    template_id,
                )
            )
        )

    def revisions(self, *, template_id: str, cursor: dict | None = None) -> dict:
        """保留模板历史的原调用签名。"""
        return encode(self.queries.revisions(template_id, _cursor(cursor)))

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
                return self._insert(template_id, snapshot)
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
        config: AgentTemplateConfig,
        *,
        previous: dict | None = None,
    ) -> dict:
        document = config.document()
        now = _now()
        number = previous["revision"] + 1 if previous else 1
        created = previous["created_at"] if previous else now
        if self._check_write:
            self._check_write(
                {
                    "format": TEMPLATE_FORMAT,
                    "template_id": template_id,
                    "revision": number,
                    "is_latest": True,
                    **document,
                    "reference_count": 0,
                    "created_at": created,
                    "updated_at": now,
                    "archived_at": None,
                }
            )
        if previous:
            self._db.execute(
                """
                UPDATE agent_templates SET is_latest = 0, updated_at = ?
                WHERE template_id = ? AND revision = ?
                """,
                (now, template_id, previous["revision"]),
            )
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
                now,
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
            return Write(self._insert(template_id, snapshot, previous=latest), True)

    def archive(self, *, template_id: str, expected_revision: int) -> Write:
        """归档整份模板，所有历史修订保持可读。"""
        with transaction(self._db):
            latest = self.get(template_id=template_id)
            revision(expected_revision, latest["revision"])
            if latest["archived_at"]:
                return Write(latest, False)
            now = _now()
            if self._check_write:
                self._check_write({**latest, "archived_at": now, "updated_at": now})
            self._db.execute(
                "UPDATE agent_templates SET archived_at = ?, updated_at = ? WHERE template_id = ?",
                (now, now, template_id),
            )
            return Write(self.get(template_id=template_id), True)
