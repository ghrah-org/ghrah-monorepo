"""从真实查询签名和 Provider 的分片规则导出公开契约，不装配运行时。"""

from collections.abc import Callable
from dataclasses import dataclass
from inspect import Parameter, signature
from typing import Annotated, Literal, NotRequired, TypedDict, get_type_hints

from ghrah.agent_management import HISTORY_FRAGMENT_SIZE, HISTORY_HANDLERS
from ghrah.legacy.ability.records import JsonValue
from ghrah.legacy.agents.entity.model_usage import TokenUsage
from ghrah.legacy.agents.entity.turn_contracts import TurnToolPolicy
from ghrah.legacy.agents.entity.turn_state import ToolCall
from ghrah.legacy.agents.service.agent_state import AgentState
from ghrah.legacy.agents.service.chain_records import ActionNode, AgentEvent
from ghrah.legacy.agents.service.history.records import (
    Attempt,
    Consumption,
    InputWait,
    IterationIndex,
    Progress,
    ToolCallFact,
)
from pydantic import BaseModel, ConfigDict, Field, create_model

Position = Annotated[int, Field(ge=0, lt=2**63)]
Offset = Annotated[int, Field(ge=0, multiple_of=HISTORY_FRAGMENT_SIZE)]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,128}(?![\s\S])")]


class _Request(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        regex_engine="python-re",
        json_schema_extra={
            "if": {
                "required": ["offset"],
                "properties": {"offset": {"type": "integer", "minimum": 1}},
            },
            "then": {"required": ["through"], "properties": {"through": {"type": "integer"}}},
        },
    )
    offset: Offset = 0


def _request(action: str, method: Callable) -> type[BaseModel]:
    # Provider 先取出 offset，其余关键字均来自业务签名。运行时仍严格按原类型校验。
    hints = get_type_hints(method)
    fields = {}
    for key, param in signature(method).parameters.items():
        if key == "self":
            continue
        if param.kind != Parameter.KEYWORD_ONLY or key == "offset":
            raise ValueError(f"{action} 的公开参数 {key} 与 Provider 约定冲突")
        match key:
            case "agent_id" | "branch_id" | "turn_id" | "node_id":
                raw, constrained = str, Identifier
            case "through" | "after" | "iteration":
                raw, constrained = int, Position
            case "limit":
                raw, constrained = int, Annotated[int, Field(ge=1, le=100)]
            case _:
                raise ValueError(f"{action} 新增参数 {key}，请核对公开约束")
        if hints[key] == (raw | None):
            constrained = constrained | None
        elif hints[key] != raw:
            raise ValueError(f"{action} 的参数 {key} 类型发生变化")
        fields[key] = (constrained, ... if param.default is Parameter.empty else param.default)
    return create_model(action, __base__=_Request, **fields)


class Fragment(BaseModel, extra="forbid"):
    """一段 ASCII 转义的 JSON 文本。按 offset 顺序拼接全部片段后只解析一次。"""

    through: Position
    offset: Offset
    json_fragment: Annotated[str, Field(min_length=1, max_length=HISTORY_FRAGMENT_SIZE)]
    next_offset: Annotated[int, Field(gt=0, multiple_of=HISTORY_FRAGMENT_SIZE)] | None


class Events(BaseModel, extra="forbid"):
    """事件页。next_after 为 null 时已读完固定上界内的事件。"""

    agent_id: str
    through: Position
    events: Annotated[list[AgentEvent], Field(max_length=100)]
    next_after: Position | None


class _Branch(BaseModel, extra="forbid"):
    agent_id: str
    branch_id: str
    through: Position
    head_node_id: str


class State(_Branch):
    """node 是查询目标，head_node_id 是通过历史截止位置确定的分支头。"""

    node: ActionNode
    configuration_node_id: str
    state: AgentState
    attachments: Literal["references_only"]


@dataclass(frozen=True, slots=True)
class ToolHistory(ToolCallFact):
    """被裁剪的调用不返回结果、效果或错误码。"""

    status: Literal["planned", "dispatched", "received", "adopted", "clipped"]


class _TurnScope(_Branch):
    turn_id: str
    source_branch_id: str
    visible_through: Position
    clipped: bool
    tools: list[ToolHistory]


class Turn(_TurnScope):
    """轮次在所选分支上可见的进度和消费明细。"""

    state: Literal[
        "processing", "paused", "resume_queued", "completed", "failed", "interrupted", "clipped"
    ]
    progress: Progress
    iterations: list[IterationIndex]
    consumptions: list[Consumption]
    waits: list[InputWait]


class Reply(BaseModel, extra="forbid"):
    """计量回执的公开字段，内部诊断已移除。"""

    call_id: str
    endpoint: str | None
    model: str | None
    text: str | None
    error: str | None
    usage: TokenUsage | None
    tool_calls: list[ToolCall]


@dataclass(frozen=True, slots=True)
class AttemptHistory(Attempt):
    """一次物理请求的状态，只有采用过的回执才有节点。"""

    receipt: str | ToolCall | Reply | None
    status: Literal["prepared", "dispatched", "interrupted", "received", "resolved"]


class TextBlock(TypedDict):
    type: Literal["text"]
    text: str


class AttachmentBlock(TypedDict):
    type: Literal["image", "file"]
    attachment_id: str


class MessageInput(TypedDict):
    role: Literal["system", "user", "assistant"]
    text: str
    blocks: NotRequired[list[TextBlock | AttachmentBlock]]


class Call(TypedDict):
    call_id: str
    name: str
    arguments: dict[str, JsonValue]
    visible_text: str


class CallInput(TypedDict):
    tool_call: Call


class Result(TypedDict):
    call_id: str
    value: JsonValue


class ResultInput(TypedDict):
    tool_result: Result


class Iteration(_TurnScope):
    """固定的模型输入及策略，逻辑请求可以有多次物理尝试。"""

    iteration: Position
    request_id: str
    base_node_id: str
    state_node_id: str
    configuration_node_id: str
    delivery_cutoff: int
    configuration_cutoff: int
    delivery_ids: list[str]
    inputs: list[MessageInput | CallInput | ResultInput]
    replacements: list[tuple[int, int, str]]
    managed: bool
    policy: TurnToolPolicy
    attempts: Annotated[list[AttemptHistory], Field(min_length=1)]
    adopted_call_id: str | None


def handlers() -> dict[str, dict]:
    """从分派表读取动作、签名和文档，补齐包含传输分片的结果类型。"""
    outputs = {
        "agent_history_events": Events,
        "agent_history_state": State,
        "agent_history_turn": Turn,
        "agent_history_iteration": Iteration,
    }
    if outputs.keys() != HISTORY_HANDLERS.keys():
        raise ValueError("历史动作和公开结果类型不一致")
    return {
        name: {
            "handler": method,
            "input": _request(name, method),
            "output": outputs[name] | Fragment,
        }
        for name, method in HISTORY_HANDLERS.items()
    }
