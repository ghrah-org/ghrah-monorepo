"""测试夹具通过正式模板读写服务构造和核对修订。"""

import sqlite3
from collections.abc import Callable

from ghrah_subject.adapters.persistence.template_reader import SQLiteTemplateReader
from ghrah_subject.bootstrap.composition import template_commands
from ghrah_subject.entity.persistence import TemplateCursor, TemplateFilter
from ghrah_subject.entity.template_dto import (
    TemplateArchiveInputDTO,
    TemplateCreateInputDTO,
    TemplateUpdateInputDTO,
)
from ghrah_subject.routing.template_models import decode
from ghrah_subject.serialization import encode
from ghrah_subject.service.templates.queries import TemplateQueries
from ghrah_subject.storage import SubjectError, Write


def _cursor(cursor: dict | None) -> TemplateCursor | None:
    if cursor is not None and (
        not isinstance(cursor, dict) or cursor.keys() != {"template_id", "revision"}
    ):
        raise SubjectError("INVALID_ARGUMENT", "模板游标无效")
    return TemplateCursor(**cursor) if cursor else None


class TemplateFixture:
    """使用 Subject 现有连接管理模板修订与归档。"""

    def __init__(
        self, db: sqlite3.Connection, *, check_write: Callable[[dict], None] | None = None
    ) -> None:
        self.commands = template_commands(db, check_write)

        self.queries = TemplateQueries(SQLiteTemplateReader(db))

    def get(self, *, template_id: str, revision: int | None = None) -> dict:
        """读取指定修订。"""
        return encode(self.queries.get(template_id, revision))

    def members(self, *, template_id: str, revision: int | None = None) -> dict:
        """读取成员快照。"""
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
        """按原请求身份创建或重放。"""
        request = decode(TemplateCreateInputDTO, {"request_id": request_id, "config": config})
        result = self.commands.create(principal, request.request_id, request.config)
        return Write(encode(result.value), result.changed)

    def update(self, *, template_id: str, expected_revision: int, config: dict) -> Write:
        """追加指定模板的下一修订。"""
        request = decode(
            TemplateUpdateInputDTO,
            {"template_id": template_id, "expected_revision": expected_revision, "config": config},
        )
        result = self.commands.update(
            request.template_id, request.expected_revision, request.config
        )
        return Write(encode(result.value), result.changed)

    def archive(self, *, template_id: str, expected_revision: int) -> Write:
        """归档指定模板。"""
        request = decode(
            TemplateArchiveInputDTO,
            {"template_id": template_id, "expected_revision": expected_revision},
        )
        result = self.commands.archive(request.template_id, request.expected_revision)
        return Write(encode(result.value), result.changed)
