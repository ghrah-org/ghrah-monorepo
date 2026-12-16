"""只读项目目录与子资源需要的项目状态。"""

from typing import TypedDict

from ..validation import PAGE_SIZE, page, page_args, resource_id
from .ports import ProjectReader


class ProjectStatus(TypedDict):
    """项目下属资源所需的最小状态。"""

    archived: bool
    on_restart: str


class ProjectQueries:
    """从只读接口构造公开视图和内部状态。"""

    def __init__(self, reader: ProjectReader) -> None:
        self._reader = reader

    def list(
        self, *, cursor: str | None = None, limit: int = PAGE_SIZE, include_archived: bool = False
    ) -> dict:
        """按稳定游标分页列出项目。"""
        after, count = page_args(cursor, limit, include_archived)
        records = self._reader.scan(after, count, include_archived)
        return page([record.view() for record in records], limit, "project_id")

    def get(self, *, project_id: str) -> dict:
        """读取项目的业务记录。"""
        return self._reader.read(resource_id(project_id)).view()

    def status(self, project_id: str, *, writable: bool = False) -> ProjectStatus:
        """核对项目状态，写入子资源时应在其提交事务内调用。"""
        record = self._reader.read(resource_id(project_id))
        if writable:
            record.require_writable()
        return {"archived": record.archived, "on_restart": record.on_restart}

    def other_ids(self, project_id: str) -> tuple[str, ...]:
        """为工作区隔离检查列举其他项目，含所有归档项目。"""
        return self._reader.other_ids(resource_id(project_id))
