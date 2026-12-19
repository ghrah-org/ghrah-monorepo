"""在已初始化的 Subject 主库上提交模板修订、归档和创建回执。"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from ...entity.common import SubjectError
from ...entity.persistence import CreationKey
from ...entity.template_config import TemplateDetail, TemplateWrite
from ...routing.template_models import encode
from ...storage import once, transaction
from .template_codec import decode_receipt, encode_columns
from .template_reader import SQLiteTemplateReader


@dataclass(frozen=True, slots=True)
class SQLiteTemplateWriter:
    db: sqlite3.Connection
    check_write: Callable[[dict], None] | None = None

    def _current(self, template_id: str) -> TemplateDetail:
        detail = SQLiteTemplateReader(self.db).detail(template_id, None)
        if detail is None:
            raise SubjectError("NOT_FOUND", "模板或修订不存在")
        return detail

    def _check(self, value: TemplateDetail) -> None:
        if self.check_write is not None:
            self.check_write(encode(value))

    def _insert(self, detail: TemplateDetail) -> None:
        self.db.execute(
            """INSERT INTO agent_templates
                (template_id, revision, is_latest, format, metadata, model, prompt,
                 context_policy, available_members, permission_request, path_request,
                 created_at, updated_at, archived_at)
            VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
            (
                detail.template_id,
                detail.revision,
                detail.format,
                *encode_columns(detail),
                detail.created_at,
                detail.updated_at,
            ),
        )

    def create_once(
        self, key: CreationKey, decide: Callable[[bool], TemplateDetail]
    ) -> TemplateWrite:
        """先核对原请求，首次写入才检查全历史身份并在同一事务保存回执。"""

        created: TemplateDetail | None = None

        def create() -> dict:
            nonlocal created
            meta = key.arguments.metadata
            existing = self.db.execute(
                """SELECT 1 FROM agent_templates
                   WHERE json_extract(metadata,'$.namespace')=?
                     AND json_extract(metadata,'$.name')=? LIMIT 1""",
                (meta.namespace, meta.name),
            ).fetchone()
            detail = decide(existing is not None)
            self._check(detail)
            self._insert(detail)
            created = detail
            return encode(detail)

        result = once(
            self.db, key.principal, "template_create", key.request_id, encode(key.arguments), create
        )
        return TemplateWrite(
            created if created is not None else decode_receipt(result.value), result.changed
        )

    def revise(
        self, template_id: str, decide: Callable[[TemplateDetail], TemplateDetail]
    ) -> TemplateWrite:
        """持有写锁后读取最新修订，降旧与追加任一步失败都回滚。"""
        with transaction(self.db):
            current = self._current(template_id)
            detail = decide(current)
            self._check(detail)
            changed = self.db.execute(
                """UPDATE agent_templates SET is_latest=0, updated_at=?
                   WHERE template_id=? AND revision=? AND is_latest=1 AND archived_at IS NULL""",
                (detail.updated_at, template_id, current.revision),
            )
            if changed.rowcount != 1:
                raise SubjectError("REVISION_CONFLICT", "模板最新修订已变化")
            self._insert(detail)
            return TemplateWrite(detail, True)

    def archive(
        self, template_id: str, decide: Callable[[TemplateDetail], TemplateDetail | None]
    ) -> TemplateWrite:
        """归档全部修订，重复归档不执行更新。"""
        with transaction(self.db):
            current = self._current(template_id)
            detail = decide(current)
            if detail is None:
                return TemplateWrite(current, False)
            self._check(detail)
            self.db.execute(
                "UPDATE agent_templates SET archived_at=?, updated_at=? WHERE template_id=?",
                (detail.archived_at, detail.updated_at, template_id),
            )
            return TemplateWrite(detail, True)
