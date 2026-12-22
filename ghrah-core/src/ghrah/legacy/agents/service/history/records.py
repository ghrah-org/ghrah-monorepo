"""用于重建历史的事实，保留原始位置，不预判展示状态。"""

from dataclasses import dataclass

from ghrah.legacy.ability.records import JsonValue
from ghrah.legacy.agents.entity.turn_contracts import TurnToolPolicy
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint


@dataclass(frozen=True, slots=True)
class Progress:
    """轮次进度事件。"""

    kind: str
    error_code: str | None
    execution_generation: int
    position: int


@dataclass(frozen=True, slots=True)
class IterationIndex:
    """截止时可见的逻辑请求及已登记的尝试数量。"""

    iteration: int
    request_id: str
    state_node_id: str
    attempts: int


@dataclass(frozen=True, slots=True)
class Consumption:
    """投递被采用的顺序与来源。"""

    position: int
    iteration: int
    delivery_id: str
    message_id: str
    purpose: str
    node_id: str
    event_id: str
    source_turn_id: str | None
    model_step: int | None
    tool_position: int | None
    task_id: str | None
    result_ref: str | None


@dataclass(frozen=True, slots=True)
class InputWait:
    """一次人工输入请求最近的可见事件。"""

    request_id: str
    kind: str
    model_step: int
    position: int
    call_id: str
    status: str
    event_position: int


@dataclass(frozen=True, slots=True)
class IterationInput:
    """一次逻辑请求固定的输入和工具策略。"""

    request_id: str
    base_node_id: str
    state_node_id: str
    checkpoint: ExecutionCheckpoint
    managed: bool
    delivery_cutoff: int
    configuration_cutoff: int
    delivery_ids: tuple[str, ...]
    configuration_node_id: str
    policy: TurnToolPolicy


@dataclass(frozen=True, slots=True)
class Attempt:
    """一次物理请求各阶段的事件位置及原始回执。"""

    call_id: str
    instance_id: str
    generation: int
    position: int
    dispatched: int | None
    interrupted: int | None
    received: int | None
    resolved: int | None
    node_id: str | None
    error_code: str | None
    receipt: JsonValue | None


@dataclass(frozen=True, slots=True)
class ToolCallFact:
    """一次工具声明及截止前已发生的派发、收存和采用。"""

    model_step: int
    position: int
    decision_node_id: str
    call_id: str
    tool_name: str
    binding_id: str | None
    tool_ref: JsonValue | None
    target_ref: JsonValue | None
    dispatched: int | None
    generation: int | None
    received: int | None
    adopted: int | None
    node_id: str | None
    error_code: str | None
    effect: str | None
    result: JsonValue | None
