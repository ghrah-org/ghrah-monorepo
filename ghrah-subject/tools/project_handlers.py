"""从项目目录绑定方法读取签名，为外层 Provider 指定公开结果。"""

import sqlite3
from contextlib import closing
from typing import Annotated, Literal, get_type_hints

from ghrah_subject.projects import RESTART_POLICIES, Projects
from ghrah_subject.protocol import REQUEST_ACTIONS
from ghrah_subject.routing.actions import Action
from ghrah_subject.routing.dispatch import index_routes
from ghrah_subject.routing.routes import ROUTES
from ghrah_subject.validation import PAGE_SIZE
from pydantic import BaseModel, Field
from room_handlers import handlers as room_handlers
from template_handlers import _schema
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


def creation_handler() -> dict:
    """创建只在项目资源发布。公开回执不含内部效果证据。"""
    route = index_routes(ROUTES)[Action.PROJECT_AGENT_CREATE]
    inputs = _schema(route.input, "validation")
    output = _schema(get_type_hints(route.output)["value"], "serialization")
    for schema in (inputs, output):
        fields = schema["properties"]
        fields["project_id"].update(pattern="^[0-9a-f]{32}$", maxLength=32)
        fields["template_revision"].update(minimum=1, maximum=2**53 - 1)
    inputs["properties"]["abilities"]["anyOf"][0]["maxItems"] = 300
    member = inputs["$defs"]["SelectedMember"]
    member["if"] = {"properties": {"ability_type": {"const": "external"}}}
    member["then"] = {"properties": {"version": {"type": "string"}}}
    output["properties"]["agent_id"].update(pattern="^[0-9a-f]{32}$", maxLength=32)
    output["properties"]["revision"].update(minimum=0)
    output["required"].remove("deletion_state")
    output["properties"]["deletion_state"] = {"enum": ["deleting", "deleted"], "type": "string"}
    return {
        "handler": route.handler,
        "input": inputs,
        "output": output,
        "kind": "command",
        "semantics": "按精确模板修订创建并登记 Agent，返回当前项目关系。"
        "不会启动、入室或授予工作目录。",
        "constraints": [
            "浏览器须提供 project_id。"
            "使用 /projects/{project_id}/agents 句柄时可省略，同名字段必须与路径一致。",
            "省略 abilities 或传 null 选择全部成员。空数组不授予任何成员。",
            "首次受理冻结指定修订的 temperature、top_p、top_k 和 max_output_tokens。"
            "兼容 max_tokens。端点协议限制在运行时核验。审批及正向路径申请不产生授权。",
            "无法实施的路径拒绝、非默认窗口或上下文覆盖、无映射的模型参数需要先修订模板。",
        ],
        "example": {
            "project_id": "a" * 32,
            "request_id": "agent-1",
            "template_id": "b" * 32,
            "template_revision": 1,
            "name": "助手",
        },
        "idempotency": "同一主体同号同输入继续原请求。已登记时返回当前关系。",
        "errors": {
            "INVALID_ARGUMENT": "字段、修订或成员选择无效。",
            "TEMPLATE_CONFIG_UNSUPPORTED": "指定修订含无法执行的配置，未写入创建意图。",
            "ACCESS_DENIED": "未获创建许可。",
            "NOT_FOUND": "项目或模板修订不存在。",
            "PROJECT_ARCHIVED": "项目已归档。",
            "TEMPLATE_ARCHIVED": "模板已归档。",
            "IDEMPOTENCY_CONFLICT": "同号输入变化。",
            "CREATION_PAUSED": "创建已暂停，不受理新请求，保留原请求查证与登记。",
            "CREATION_PENDING": "结果待确认。",
            "STORAGE_UNAVAILABLE": "项目存储不可用。",
        },
        "retry": "结果待确认时保留原请求号和输入。已归档时停止派发。",
    }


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
        result = {
            name: {
                "handler": handler,
                "context": ["principal"] if name in REQUEST_ACTIONS else [],
                "output": outputs[name],
            }
            for name, handler in actions.items()
        }
        for group in (
            template_handlers(),
            {Action.PROJECT_AGENT_CREATE.value: creation_handler()},
            room_handlers(),
        ):
            if duplicates := result.keys() & group.keys():
                raise ValueError(f"项目动作重复注册 {sorted(duplicates)}")
            result.update(group)
        return result
