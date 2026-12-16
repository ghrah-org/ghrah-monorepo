"""项目目录需要的只读能力和原子写入保证。"""

from collections.abc import Callable
from typing import Protocol

from .models import Project

type Decision = Callable[[Project], Project]


class ProjectReader(Protocol):
    """只提供项目查询，无须实现任何命令。"""

    def read(self, project_id: str) -> Project:
        """按身份读取当前记录，不存在时报 NOT_FOUND。"""
        ...

    def scan(self, after: str, count: int, include_archived: bool) -> list[Project]:
        """按项目 ID 升序返回游标之后至多 count 条候选记录。"""
        ...

    def other_ids(self, project_id: str) -> tuple[str, ...]:
        """枚举其余所有项目，包含已归档项目，不分页。"""
        ...


class ProjectWriter(Protocol):
    """一次调用提交一项完整命令，返回权威记录和实际变更标志。"""

    def create_once(
        self, principal: str, request_id: str, candidate: Project
    ) -> tuple[Project, bool]:
        """按主体和请求号原子保存项目与首次回执，重放核对名称和描述。"""
        ...

    def change(self, project_id: str, decide: Decision) -> tuple[Project, bool]:
        """在同一原子操作中读取当前记录、调用纯决策并按所读修订提交。"""
        ...
