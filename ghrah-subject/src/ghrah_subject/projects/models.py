"""项目记录及不依赖存储的状态变更规则。"""

from dataclasses import dataclass, replace

from ..results import SubjectError
from ..validation import revision

DEFAULT_ON_RESTART = "resume"
RESTART_POLICIES = (DEFAULT_ON_RESTART, "pause", "drop")


@dataclass(frozen=True, slots=True)
class Project:
    """项目目录持有的业务事实。"""

    project_id: str
    name: str
    description: str
    archived: bool = False
    revision: int = 0
    on_restart: str = DEFAULT_ON_RESTART

    def view(self) -> dict:
        """构造列表、详情与写入回执共用的基础字段。"""
        return {
            "project_id": self.project_id,
            "name": self.name,
            "description": self.description,
            "archived": self.archived,
            "revision": self.revision,
            "on_restart": self.on_restart,
        }

    def require_writable(self) -> None:
        """归档项目拒绝编辑和新增子资源。"""
        if self.archived:
            raise SubjectError("PROJECT_ARCHIVED", "请先恢复已归档的项目")

    def edit(self, expected: int, name: str, description: str, on_restart: str | None) -> Project:
        """按修订应用已校验的展示信息和可选重启策略。"""
        self.require_writable()
        revision(expected, self.revision)
        policy = self.on_restart if on_restart is None else on_restart
        if (name, description, policy) == (self.name, self.description, self.on_restart):
            return self
        return replace(
            self, name=name, description=description, on_restart=policy, revision=self.revision + 1
        )

    def set_archived(self, expected: int, archived: bool) -> Project:
        """核对修订后归档或恢复，重复设置不推进修订。"""
        revision(expected, self.revision)
        if archived == self.archived:
            return self
        return replace(self, archived=archived, revision=self.revision + 1)
