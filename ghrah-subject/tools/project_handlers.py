"""从项目目录绑定方法读取签名，为外层 Provider 指定公开结果。"""

import sqlite3
from contextlib import closing
from typing import Annotated, Literal

from ghrah_subject.projects import RESTART_POLICIES, Projects
from ghrah_subject.protocol import REQUEST_ACTIONS
from ghrah_subject.validation import PAGE_SIZE
from pydantic import BaseModel, Field
from template_handlers import handlers as template_handlers

Identifier = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$", max_length=32)]
Access = Literal["read", "write"] | None


class ProjectRecord(BaseModel, extra="forbid"):
    """项目基础字段，写入回执和列表条目均使用这一结构。"""

    project_id: Identifier
    name: str
    description: str
    archived: bool
    revision: Annotated[int, Field(ge=0)]
    on_restart: Literal[*RESTART_POLICIES]


class ProjectPage(BaseModel, extra="forbid"):
    """本页项目及下一页游标。游标为 null 表示已经读完。"""

    items: Annotated[list[ProjectRecord], Field(max_length=PAGE_SIZE)]
    next_cursor: Identifier | None


class ManagedProject(ProjectRecord):
    """启用 Agent 管理后，详情还包含当前装配和授权决定的能力。"""

    agent_management: Literal[True]
    agent_usage: bool
    agent_delete: bool
    agent_workspace: Access
    agent_abilities: Access
    agent_branch_read: bool
    agent_action_chain: bool
    agent_context_write: bool
    agent_branch_fork: bool
    agent_branch_configuration: bool
    agent_branch_update: bool
    agent_branch_compaction_read: bool
    agent_branch_compaction_write: bool
    agent_turn_control: bool
    agent_execution_write: bool
    room_chat: bool
    room_default_branch_write: bool
    room_history_archive: bool


def handlers() -> dict[str, dict]:
    """仅供签名反射。创建空的内存连接以绑定处理器，不打开业务库。"""
    outputs = {
        "project_list": ProjectPage,
        "project_get": ProjectRecord | ManagedProject,
        "project_create": ProjectRecord,
        "project_update": ProjectRecord,
        "project_archive": ProjectRecord,
        "project_restore": ProjectRecord,
    }
    with closing(sqlite3.connect(":memory:")) as db:
        actions = Projects(db).handlers()
        if actions.keys() != outputs.keys():
            raise ValueError("项目处理器与公开回包映射不一致，请核对新增或移除的动作")
        queries = template_handlers()
        if duplicates := queries.keys() & actions.keys():
            raise ValueError(f"项目查询重复注册 {sorted(duplicates)}")
        return {
            name: {
                "handler": handler,
                "context": ["principal"] if name in REQUEST_ACTIONS else [],
                "output": outputs[name],
            }
            for name, handler in actions.items()
        } | queries
