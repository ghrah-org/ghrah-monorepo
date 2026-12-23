"""模板查询不持有写端口，不依赖在线目录。"""

import re
from dataclasses import dataclass, replace

from ...entity.common import SubjectError
from ...entity.persistence import SummaryPage, TemplateCursor, TemplateFilter
from ...entity.template_config import MemberSnapshot, TemplateDetail
from .ports import TemplateReader


def check_ref(template_id: str, revision: int | None) -> None:
    """校验精确引用，修订缺省时才允许读最新。"""
    if not isinstance(template_id, str) or not re.fullmatch("[0-9a-f]{32}", template_id):
        raise SubjectError("INVALID_ARGUMENT", "模板标识无效")
    if revision is not None and (type(revision) is not int or not 1 <= revision < 2**53):
        raise SubjectError("INVALID_ARGUMENT", "模板修订或游标无效")


@dataclass(frozen=True, slots=True)
class TemplateQueries:
    reader: TemplateReader

    def list(self, filters: TemplateFilter) -> SummaryPage:
        """核对筛选与续页身份，查询可见摘要。"""
        if filters.template_id is not None:
            check_ref(filters.template_id, None)
        if cursor := filters.cursor:
            check_ref(cursor.template_id, cursor.revision)
            if cursor.revision is None or (
                filters.template_id and cursor.template_id != filters.template_id
            ):
                raise SubjectError("INVALID_ARGUMENT", "模板游标无效")
        if type(filters.include_archived) is not bool or type(filters.include_history) is not bool:
            raise SubjectError("INVALID_ARGUMENT", "模板筛选参数无效")
        if (
            not isinstance(filters.query, str)
            or "\0" in filters.query
            or len(filters.query.strip().encode()) > 192
        ):
            raise SubjectError("INVALID_ARGUMENT", "模板搜索参数无效")
        return self.reader.page(replace(filters, query=filters.query.strip().lower()))

    def revisions(self, template_id: str, cursor: TemplateCursor | None) -> SummaryPage:
        """历史包括归档项。"""
        check_ref(template_id, None)
        return self.list(TemplateFilter(cursor, True, True, template_id=template_id))

    def get(self, template_id: str, revision: int | None) -> TemplateDetail:
        """读取指定修订或当前修订。"""
        check_ref(template_id, revision)
        result = self.reader.detail(template_id, revision)
        if result is None:
            raise SubjectError("NOT_FOUND", "模板或修订不存在")
        return result

    def members(self, template_id: str, revision: int | None) -> MemberSnapshot:
        """只读取已保存成员。"""
        check_ref(template_id, revision)
        result = self.reader.members(template_id, revision)
        if result is None:
            raise SubjectError("NOT_FOUND", "模板或修订不存在")
        return result
