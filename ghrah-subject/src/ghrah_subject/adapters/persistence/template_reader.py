"""在已初始化的 Subject 主库上读取模板，不建表、不另开连接。"""

import json
import sqlite3
from dataclasses import asdict, dataclass

from ...entity.common import SubjectError
from ...entity.persistence import SummaryPage, TemplateCursor, TemplateFilter
from ...entity.template_config import (
    MemberSnapshot,
    SummaryMetadata,
    TemplateDetail,
    TemplateSummary,
)
from ...validation import PAGE_BYTES, PAGE_SIZE
from .template_codec import check_format, decode_detail, decode_members

_SELECT = """
SELECT template_id, revision, is_latest, format, metadata, model, prompt,
       context_policy, available_members, permission_request, path_request,
       created_at, updated_at, archived_at,
       (SELECT count(*) FROM project_agents AS a
        LEFT JOIN agent_deletions AS d ON d.agent_id = a.agent_id
        WHERE a.template_id = agent_templates.template_id
          AND a.template_revision = agent_templates.revision
          AND coalesce(d.finished, 0) = 0) AS reference_count
FROM agent_templates
"""
_SUMMARY = """
SELECT template_id, revision, is_latest, format, created_at, updated_at,
       archived_at, json_extract(metadata, '$.namespace') AS namespace,
       json_extract(metadata, '$.name') AS name, metadata -> '$.title' AS title,
       metadata -> '$.tags' AS tags, json_extract(metadata, '$.deprecated') AS deprecated
FROM agent_templates
"""
# 48 × 128 个标签字符与 160 个标题字符最坏每字符转义为 6 字节，另留身份和页头空间。
_SINGLE_PAGE_BYTES = 40 * 1024


_REFERENCE = " WHERE template_id = ? AND ((? IS NULL AND is_latest = 1) OR revision = ?)"
_MEMBERS = """
SELECT template_id, revision, is_latest, format, available_members
FROM agent_templates
"""


def _summary(row: sqlite3.Row) -> TemplateSummary:
    check_format(row)
    return TemplateSummary(
        row["template_id"],
        row["revision"],
        bool(row["is_latest"]),
        row["format"],
        row["reference_count"],
        row["created_at"],
        row["updated_at"],
        row["archived_at"],
        SummaryMetadata(
            row["namespace"],
            row["name"],
            json.loads(row["title"]) if row["title"] is not None else "",
            tuple(json.loads(row["tags"])) if row["tags"] is not None else (),
            bool(row["deprecated"]),
        ),
    )


def _summary_page(rows: list[sqlite3.Row]) -> SummaryPage:
    items = []
    cursor = None
    used = 0
    for index, row in enumerate(rows[:PAGE_SIZE]):
        item = _summary(row)
        next_cursor = (
            TemplateCursor(item.template_id, item.revision) if index + 1 < len(rows) else None
        )
        # 与普通 RPC 相同的 UTF-8 编码，包含分隔符、页头和本次实际游标。
        used += len(json.dumps(asdict(item), ensure_ascii=False).encode()) + (2 if items else 0)
        size = used + len(
            json.dumps(
                {"items": [], "next_cursor": asdict(next_cursor) if next_cursor else None}
            ).encode()
        )
        if items and size > PAGE_BYTES:
            break
        if size > _SINGLE_PAGE_BYTES:
            raise SubjectError("RECORD_TOO_LARGE", "模板摘要超过单条传输上限")
        items.append(item)
        cursor = next_cursor
    return SummaryPage(tuple(items), cursor)


@dataclass(frozen=True, slots=True)
class SQLiteTemplateReader:
    _db: sqlite3.Connection

    def detail(self, template_id: str, revision: int | None) -> TemplateDetail | None:
        """指定修订缺失时不回退。"""
        row = self._db.execute(_SELECT + _REFERENCE, (template_id, revision, revision)).fetchone()
        return decode_detail(row) if row else None

    def members(self, template_id: str, revision: int | None) -> MemberSnapshot | None:
        """只投影成员和身份信息。"""
        row = self._db.execute(_MEMBERS + _REFERENCE, (template_id, revision, revision)).fetchone()
        return decode_members(row) if row else None

    def page(self, filters: TemplateFilter) -> SummaryPage:
        """按身份升序、修订降序取一页并预读一条以判断是否继续。"""
        namespace, name, before = "", "", 0
        template_id = filters.template_id
        if cursor := filters.cursor:
            before = cursor.revision
            identity = self._db.execute(
                """
                SELECT json_extract(metadata, '$.namespace'), json_extract(metadata, '$.name')
                FROM agent_templates WHERE template_id = ? AND revision = ?
            """,
                (cursor.template_id, before),
            ).fetchone()
            if identity is None:
                raise SubjectError("INVALID_ARGUMENT", "模板游标无效")
            namespace, name = identity
        if (
            template_id is not None
            and self._db.execute(
                "SELECT 1 FROM agent_templates WHERE template_id = ? LIMIT 1", (template_id,)
            ).fetchone()
            is None
        ):
            raise SubjectError("NOT_FOUND", "模板或修订不存在")
        needle = filters.query
        rows = self._db.execute(
            "WITH page AS MATERIALIZED ("
            + _SUMMARY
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
            ), counts AS (
                SELECT a.template_id, a.template_revision, count(*) AS refs
                FROM project_agents AS a JOIN page AS p
                  ON p.template_id = a.template_id AND p.revision = a.template_revision
                LEFT JOIN agent_deletions AS d ON d.agent_id = a.agent_id
                WHERE coalesce(d.finished, 0) = 0
                GROUP BY a.template_id, a.template_revision
            )
            SELECT p.template_id, p.revision, p.is_latest, p.format, p.created_at, p.updated_at,
                   p.archived_at, p.namespace, p.name, p.title, p.tags, p.deprecated,
                   coalesce(c.refs, 0) AS reference_count
            FROM page AS p LEFT JOIN counts AS c
              ON p.template_id = c.template_id AND p.revision = c.template_revision
            ORDER BY p.namespace, p.name, p.revision DESC
            """,
            (
                namespace,
                name,
                namespace,
                name,
                before,
                template_id,
                template_id,
                filters.include_archived,
                filters.include_history,
                needle,
                needle,
                needle,
                needle,
                PAGE_SIZE + 1,
            ),
        )
        return _summary_page(rows.fetchall())
