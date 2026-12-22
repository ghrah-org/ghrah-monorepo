"""普通管理与项目管理共用的轮次控制。"""

from typing import cast

from ghrah.entity.common import ActionOutcome
from ghrah.legacy.agents.service.management import turn_status
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier
from ghrah.ports.agents import AgentCommandPort, ControlOperation
from ghrah.service.agents.views import message_room, turn_control_wire, turn_wire
from ghrah.service.messages.views import turn_data


def control_turn(
    commands: AgentCommandPort,
    action: str,
    /,
    *,
    agent_id: str,
    project_scope: bool,
    project_id: str | None = None,
    room_id: str | None = None,
    branch_id: str,
    turn_id: str | None = None,
    delivery_id: str | None = None,
    instance_id: str | None = None,
    generation: int = 0,
    request_id: str | None = None,
    mode: str | None = None,
) -> ActionOutcome:
    """按原分支和投递控制轮次。项目管理还需核对轮次的房间范围。"""
    commands.require_branch(agent_id, branch_id)
    scope = message_room(project_id, room_id)
    if (
        action == "pause"
        and turn_id is None
        and (
            delivery_id is instance_id is request_id is mode is None
            and type(generation) is int
            and generation == 0
        )
    ):
        current = commands.active_control_turn(agent_id, branch_id)
        value = (
            (turn_control_wire(current) if project_scope else turn_status(current))
            if current is not None and (scope is None or current.message.room == scope)
            else {"state": "idle"}
        )
        return ActionOutcome({**value, "changed": False})
    if not isinstance(turn_id, str) or not isinstance(delivery_id, str) or request_id is None:
        raise CoreError("INVALID_ARGUMENT", "轮次控制需要准确的轮次、投递和请求标识")
    if not project_scope and instance_id is not None:
        identifier(instance_id, "运行实例标识")
    if not project_scope and action != "pause" and mode is not None:
        raise CoreError("INVALID_ARGUMENT", "只有暂停动作接受暂停模式")
    if (action == "pause" and mode not in ("soft", "hard")) or (
        action != "pause" and mode is not None
    ):
        raise CoreError("INVALID_ARGUMENT", "轮次暂停模式无效")
    if project_scope:
        turn = commands.turn(agent_id, turn_id)
        room = turn.message.room
        if turn.delivery.branch_id != branch_id or (scope is not None and room != scope):
            raise CoreError("TURN_NOT_FOUND", "轮次不属于指定的 Project、Room 和分支")
    operation = cast(ControlOperation, mode if mode in ("soft", "hard") else action)
    updated, changed = commands.request_control(
        agent_id,
        branch_id=branch_id,
        turn_id=turn_id,
        delivery_id=delivery_id,
        generation=generation,
        request_id=request_id,
        instance_id=instance_id,
        operation=operation,
    )
    value = turn_wire(updated) if project_scope else turn_data(updated)
    return ActionOutcome(
        {**value, "changed": changed}, "EFFECT_OCCURRED" if changed else "NO_EFFECT"
    )
