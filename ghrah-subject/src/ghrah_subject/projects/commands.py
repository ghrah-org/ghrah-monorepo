"""项目创建、编辑和归档命令。"""

from uuid import uuid4

from ..results import SubjectError, Write
from ..validation import request_key, resource_id, text
from .models import RESTART_POLICIES, Project
from .ports import Decision, ProjectWriter


class ProjectCommands:
    """校验输入并把单次状态决策交给原子写接口。"""

    def __init__(self, writer: ProjectWriter) -> None:
        self._writer = writer

    def create(
        self, principal: str, /, *, request_id: str, name: str, description: str = ""
    ) -> Write:
        """幂等创建项目，重试返回首次提交的记录。"""
        name, description = text(name, 160), text(description, 1600, empty=True)
        record, changed = self._writer.create_once(
            principal, request_key(request_id), Project(uuid4().hex, name, description)
        )
        return Write(record.view(), changed)

    def update(
        self,
        *,
        project_id: str,
        expected_revision: int,
        name: str,
        description: str,
        on_restart: str | None = None,
    ) -> Write:
        """按修订更新项目展示与重启恢复策略。"""
        name, description = text(name, 160), text(description, 1600, empty=True)
        if on_restart is not None and on_restart not in RESTART_POLICIES:
            raise SubjectError("INVALID_ARGUMENT", "项目重启恢复策略无效")
        return self._change(
            project_id, lambda old: old.edit(expected_revision, name, description, on_restart)
        )

    def archive(self, *, project_id: str, expected_revision: int) -> Write:
        """归档项目并保留子资源。"""
        return self._change(project_id, lambda old: old.set_archived(expected_revision, True))

    def restore(self, *, project_id: str, expected_revision: int) -> Write:
        """沿用同一身份恢复项目。"""
        return self._change(project_id, lambda old: old.set_archived(expected_revision, False))

    def _change(self, project_id: str, decide: Decision) -> Write:
        record, changed = self._writer.change(resource_id(project_id), decide)
        return Write(record.view(), changed)
