"""只为已绑定门面的 Room 动作生成公开协议。"""

from typing import Literal, get_type_hints

from ghrah_subject.bootstrap.declarations import ROOM_ACTIONS
from ghrah_subject.entity.common import CommandResult, QueryResult
from ghrah_subject.entity.paging import PAGE_BYTES, PAGE_SIZE
from ghrah_subject.entity.room_attachments import (
    CHUNK_BYTES,
    ENCODED_CHUNK,
    MAX_BYTES,
    MAX_RESERVATIONS,
    RESERVATION_SECONDS,
)
from ghrah_subject.entity.room_directory import PREVIEW_SIZE
from ghrah_subject.entity.room_dispatch import ChatResult
from ghrah_subject.routing.actions import Action
from ghrah_subject.routing.dispatch import index_routes
from ghrah_subject.routing.routes import ROUTES
from pydantic import TypeAdapter
from room_chat_handlers import chat_handler

_ID = {"pattern": "^[0-9a-f]{32}$", "maxLength": 32}
_SEMANTICS = {
    Action.ROOM_CHAT_READ: "按项目和 Room 读取普通页、摘要页或指定投递的版本化详情块。",
    Action.ROOM_ATTACHMENT_READ: "按原项目、Room 与附件编号读取元数据或成品分块。",
    Action.ROOM_ATTACHMENT_RESERVE: "为可写 Room 预留上传令牌。",
    Action.ROOM_ATTACHMENT_BEGIN: "以预留令牌和文件名开启临时上传。",
    Action.ROOM_ATTACHMENT_APPEND: "向已开始的上传追加一个有界块。",
    Action.ROOM_ATTACHMENT_FINISH: "核定原归属并原子提交附件。",
    Action.ROOM_ATTACHMENT_ABORT: "撤销未完成上传并释放临时文件。",
    Action.ROOM_LIST: "按 Room ID 升序列出项目下的室，默认隐藏已归档室。",
    Action.ROOM_GET: "按项目与 Room 的组合身份读取详情，已归档室仍可读取。",
    Action.ROOM_CREATE: "按调用主体和请求号创建 Room，返回首次创建的修订 0 快照。",
    Action.ROOM_UPDATE: "修改活动 Room 名称。同名不推进修订。",
    Action.ROOM_ARCHIVE: "归档 Room。既有成员、Agent 和聊天历史不变。",
    Action.ROOM_RESTORE: "恢复原 Room，保留身份和成员。",
    Action.ROOM_MEMBER_ADD: "核定可写分支后加入 Room，重入复用原分支引用。",
    Action.ROOM_MEMBER_REMOVE: "停用成员并保留历史与默认分支引用。",
    Action.ROOM_MEMBER_SET_DEFAULT_BRANCH: "经 Core 核定后切换活动成员的默认投递分支。",
    Action.ROOM_MEMBER_LIST: "按 Agent ID 升序读取成员。默认只含活动关系，"
    "include_removed 才含退出关系。"
    "归档 Agent 可见，删除中及已删除 Agent 始终排除。",
}


def _schema(model: type, mode: Literal["validation", "serialization"]) -> dict:
    schema = TypeAdapter(model).json_schema(mode=mode)
    for obj in [schema, *schema.get("$defs", {}).values()]:
        if "properties" not in obj:
            continue
        fields = obj["properties"]
        if internal := fields.keys() & {"principal", "ctx", "changed", "allowed_actions"}:
            raise ValueError(f"Room 协议含内部字段 {sorted(internal)}")
        obj["additionalProperties"] = False
        for name, field in fields.items():
            if name in {"project_id", "room_id", "agent_id", "default_branch_id"}:
                field.update(_ID)
            elif name in {"attachment_id", "upload_id", "upload_token"}:
                field.update(_ID)
            elif name == "offset":
                field.update(minimum=0, maximum=MAX_BYTES - 1)
            elif name == "next_offset":
                field["anyOf"][0].update(minimum=1, maximum=MAX_BYTES - 1)
            elif name == "data":
                field.update(minLength=4, maxLength=ENCODED_CHUNK, contentEncoding="base64")
            elif name == "size":
                field.update(minimum=1, maximum=MAX_BYTES)
            elif name == "branch_id":
                (field["anyOf"][0] if "anyOf" in field else field).update(_ID)
            elif name in {"cursor", "next_cursor"}:
                field["anyOf"][0].update(_ID)
            elif name == "limit":
                field.update(minimum=1, maximum=PAGE_SIZE)
            elif name == "member_summary":
                fields[name] = field["anyOf"][0]
            elif name == "request_id":
                field.update(pattern="^[A-Za-z0-9_-]{1,128}$", maxLength=128)
            elif name in {"revision", "count", "expected_revision"}:
                field["minimum"] = 0
            elif name == "preview":
                field["maxItems"] = PREVIEW_SIZE
            elif name == "items":
                field["maxItems"] = PAGE_SIZE
    return schema


def _history_schema(model: type, mode: Literal["validation", "serialization"]) -> dict:
    schema = TypeAdapter(model).json_schema(mode=mode)
    for obj in [schema, *schema.get("$defs", {}).values()]:
        if "properties" not in obj:
            continue
        obj["additionalProperties"] = False
        fields = obj["properties"]
        for name, field in fields.items():
            if name in {"project_id", "room_id", "agent_id", "delivery_id", "turn_id"}:
                field.update(_ID)
            elif name in {"before", "next_before", "archive_through", "sequence"}:
                field.update(pattern="^[0-9]{1,19}$")
            elif name == "offset":
                field["minimum"] = 0
            elif name == "data":
                field.update(contentEncoding="base64", minLength=4, maxLength=32768)
        if "offset" in fields and "agent_id" in fields:
            obj["if"] = {"properties": {"offset": {"minimum": 1}}}
            obj["then"] = {
                "required": ["version"],
                "properties": {"version": {"type": "string", "minLength": 1}},
            }
    if mode == "validation":
        schema["if"] = {"required": ["detail"], "properties": {"detail": {"type": "object"}}}
        schema["then"] = {"properties": {"summary": {"const": False}, "before": {"type": "null"}}}
    return schema


def _attachment(action: Action) -> dict:
    key = "c" * 32
    scope = {"project_id": "a" * 32, "room_id": "b" * 32}
    examples = {
        Action.ROOM_ATTACHMENT_READ: {**scope, "attachment_id": key, "offset": 0},
        Action.ROOM_ATTACHMENT_RESERVE: scope,
        Action.ROOM_ATTACHMENT_BEGIN: {"upload_token": key, "filename": "说明.txt"},
        Action.ROOM_ATTACHMENT_APPEND: {"upload_id": key, "data": "YWJj"},
        Action.ROOM_ATTACHMENT_FINISH: {"upload_id": key},
        Action.ROOM_ATTACHMENT_ABORT: {"upload_id": key},
    }
    errors = {"INVALID_ARGUMENT": "附件参数无效。", "ACCESS_DENIED": "入口或动作未获授权。"}
    constraints = []
    if action != Action.ROOM_ATTACHMENT_ABORT:
        errors.update(
            NOT_FOUND="原室、附件或上传不存在或已过期。",
            STORAGE_UNAVAILABLE="临时文件或存储不可用。",
        )
    if action in (
        Action.ROOM_ATTACHMENT_RESERVE,
        Action.ROOM_ATTACHMENT_BEGIN,
        Action.ROOM_ATTACHMENT_FINISH,
    ):
        errors.update(PROJECT_ARCHIVED="项目已归档。", ROOM_READ_ONLY="Room 已归档。")
    retry = "取消后重新预留。"
    if action == Action.ROOM_ATTACHMENT_READ:
        constraints.append("浏览器提供完整标识，单室句柄可省略路径中的项目与室标识。")
        constraints.append(
            f"偏移从 0 开始且小于成品字节数，每块至多 {CHUNK_BYTES} 字节。next_offset 为空时结束。"
        )
        constraints.append("metadata_only 为真时偏移必须为 0，只返回附件元数据。")
        retry = "按相同归属、附件号和偏移重读。"
    elif action == Action.ROOM_ATTACHMENT_RESERVE:
        constraints.append(
            f"仅浏览器入口。同时最多 {MAX_RESERVATIONS} 项，有效期 {RESERVATION_SECONDS} 秒。"
        )
        errors["BUSY"] = "并行上传已达上限。"
        retry = "等待已有上传结束或过期后再预留。"
    elif action == Action.ROOM_ATTACHMENT_BEGIN:
        constraints.append("由 Observer 转交单文件和令牌，文件名最多 255 个 UTF-8 字节，不含路径。")
        errors["CONFLICT"] = "该令牌已经开始上传。"
    else:
        constraints.append("仅由 Observer 通过浏览器句柄接续原上传，不提供独立 HTTP 地址。")
        if action == Action.ROOM_ATTACHMENT_APPEND:
            constraints.append(
                f"Base64 解码后每块 1 至 {CHUNK_BYTES} 字节，总计至多 {MAX_BYTES} 字节。"
                f"成功后续期 {RESERVATION_SECONDS} 秒。"
            )
            errors["TOO_LARGE"] = "附件超过上限。"
        elif action == Action.ROOM_ATTACHMENT_FINISH:
            retry = "结果不明时按原项目、Room 和上传编号作为附件编号回读成品，不能重复完成。"
        else:
            retry = "允许重复取消，已提交的成品不变。"
    return {
        "example": examples[action],
        "errors": errors,
        "constraints": constraints,
        "retry": retry,
    }


def handlers() -> dict[str, dict]:
    """从显式路由读取一对输入输出类型，写入只导出业务值。"""
    result = {}
    for name, route in index_routes(ROUTES).items():
        if name not in ROOM_ACTIONS:
            continue
        if issubclass(route.output, ChatResult):
            result[name] = chat_handler(route)
            continue
        command = issubclass(route.output, CommandResult)
        output = (
            get_type_hints(route.output)["value"]
            if issubclass(route.output, (CommandResult, QueryResult))
            else route.output
        )
        if route.action == Action.ROOM_CHAT_READ:
            result[name] = {
                "semantics": _SEMANTICS[route.action],
                "handler": route.handler,
                "kind": "query",
                "example": {"project_id": "a" * 32, "room_id": "b" * 32, "summary": True},
                "input": _history_schema(route.input, "validation"),
                "output": _history_schema(get_type_hints(route.output)["value"], "serialization"),
                "constraints": [
                    "单室句柄可省略路径标识。游标和归档边界为十进制字符串，保留原页顺序。",
                    "详情不与分页或摘要混用。指定 Agent 与轮次号或投递号之一，"
                    "非首块沿用原版本和字节偏移。",
                    "查询不建立新的投递或轮次关联。",
                ],
                "errors": {
                    "INVALID_ARGUMENT": "历史参数无效。",
                    "NOT_FOUND": "室内未找到目标。",
                    "ACCESS_DENIED": "入口未授权。",
                    "CORE_UNAVAILABLE": "历史未确认。",
                    "STALE_REFERENCE": "详情版本已变化。",
                    "STORAGE_UNAVAILABLE": "读取失败。",
                },
                "retry": "版本失效时丢弃旧块，从偏移 0 取得新版本。",
            }
            continue
        if name.startswith("room_attachment_"):
            result[name] = {
                **_attachment(route.action),
                "semantics": _SEMANTICS[route.action],
                "handler": route.handler,
                "input": _schema(route.input, "validation"),
                "output": _schema(output, "serialization"),
                "kind": "command" if command else "query",
            }
            continue
        example = {"project_id": "a" * 32}
        errors = {
            "INVALID_ARGUMENT": "标识、筛选条件或分页参数无效。",
            "NOT_FOUND": "项目或指定 Room 不存在。",
            "ACCESS_DENIED": "资源或动作未获授权。",
            "STORAGE_UNAVAILABLE": "存储读取失败。",
        }
        path = "/projects/{project_id}/rooms"
        if route.action not in (Action.ROOM_LIST, Action.ROOM_CREATE):
            path += "/{room_id}"
            example["room_id"] = "b" * 32
        constraints = [f"浏览器提供完整标识。使用 {path} 句柄可省略路径中的标识，同名字段须一致。"]
        retry = "可使用相同参数重新查询。"
        if command:
            errors.update(
                INVALID_ARGUMENT="标识、名称、请求号或修订无效。",
                PROJECT_ARCHIVED="项目已归档。",
                STORAGE_UNAVAILABLE="存储失败，提交状态可能未确认。",
            )
            if route.action in (Action.ROOM_CREATE, Action.ROOM_UPDATE):
                example["name"] = "讨论室"
                constraints.append("名称去除首尾空白后须非空，最多 160 个 UTF-8 字节。")
            if route.action == Action.ROOM_CREATE:
                example["request_id"] = "room-1"
                errors["IDEMPOTENCY_CONFLICT"] = "同主体同号的项目或规范化名称不同。"
                constraints.append("同参重放返回首次回执，后续改名或归档不改变该回执。")
                retry = "保留原请求号和输入重试。"
            else:
                example["expected_revision"] = 0
                errors["REVISION_CONFLICT"] = "预期修订与当前修订不同。"
                constraints.append("先核对修订，状态未变化时不增加修订。")
                if route.action == Action.ROOM_UPDATE:
                    errors["ROOM_ARCHIVED"] = "已归档的室不能改名。"
                if "agent_id" in route.input.__dataclass_fields__:
                    example["agent_id"] = "c" * 32
                    errors.update(
                        INVALID_ARGUMENT="标识、分支或修订无效。",
                        NOT_FOUND="项目、Room、Agent、成员或指定分支不存在。",
                        ROOM_ARCHIVED="已归档的室不能修改成员。",
                    )
                    if route.action == Action.ROOM_MEMBER_REMOVE:
                        constraints.append("允许清退已归档的 Agent，不接收 branch_id。")
                    else:
                        example["branch_id"] = "d" * 32
                        errors.update(
                            CORE_UNAVAILABLE="Core 分支核定未确认。", BRANCH_ARCHIVED="分支已归档。"
                        )
                        if route.action == Action.ROOM_MEMBER_ADD:
                            constraints.append(
                                "显式分支优先。未指定时沿用原关系的分支，首次由 Core 选择。"
                            )
                            errors.update(
                                AGENT_RETIRED="Agent 已进入删除流程。",
                                AGENT_ARCHIVED="Agent 已归档。",
                            )
                        else:
                            errors.update(
                                ROOM_READ_ONLY="成员不可投递。",
                                BRANCH_NOT_FOUND="无法核定指定分支和链头。",
                            )
                retry = "先读取当前状态，确认仍需修改后按当前修订提交。"
        elif route.action != Action.ROOM_GET:
            example["limit"] = 10
            constraints.append(
                f"每页条目合计最多 {PAGE_BYTES} 字节。按 next_cursor 续页，直到为 null。"
            )
            errors["RECORD_TOO_LARGE"] = "单条记录超过分页预算。"
        if route.action in (Action.ROOM_LIST, Action.ROOM_GET):
            example["include_member_summary"] = True
            constraints.append(
                "仅按需附带成员摘要，统计当前未进入删除流程的活动关系，"
                f"按 Agent ID 最多预览 {PREVIEW_SIZE} 人。"
            )
        result[name] = {
            "semantics": _SEMANTICS[route.action],
            "example": example,
            "constraints": constraints,
            "errors": errors,
            "retry": retry,
            "handler": route.handler,
            "input": _schema(route.input, "validation"),
            "output": _schema(output, "serialization"),
            "kind": "command" if command else "query",
        }
    return result
