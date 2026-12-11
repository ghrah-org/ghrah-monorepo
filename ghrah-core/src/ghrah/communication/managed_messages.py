"""把同一逻辑工具调用与已提交的定向消息绑定。"""

import json
import sqlite3
from uuid import uuid4

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import encode_tool_json
from ghrah.agents.directory import AgentRun, require_run
from ghrah.agents.managed_effects import DIRECTED_SEND, ManagedCallAddress
from ghrah.communication.acceptance import MessageAcceptance, Sender, require_branch
from ghrah.communication.queries import read_turn
from ghrah.communication.records import BranchTarget, DeliveryState, MessageKind
from ghrah.communication.submission import Submission
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction

MANAGED_MESSAGE_SCHEMA = """
CREATE TABLE managed_message_effects (
    turn_id TEXT NOT NULL,
    model_step INTEGER NOT NULL,
    position INTEGER NOT NULL,
    message_id TEXT NOT NULL UNIQUE REFERENCES messages(message_id),
    PRIMARY KEY (turn_id, model_step, position),
    FOREIGN KEY (turn_id, model_step, position)
        REFERENCES managed_tool_calls(turn_id, model_step, position)
)
"""


def effect_receipt(
    db: sqlite3.Connection, turn_id: str, model_step: int, position: int
) -> dict[str, str] | None:
    """读取已提交的稳定消息回执，不重新发信。"""
    row = db.execute(
        """SELECT effect.message_id, d.delivery_id, t.turn_id, d.branch_id
           FROM managed_message_effects AS effect
           JOIN deliveries d ON d.message_id = effect.message_id
           JOIN turns t USING (delivery_id)
           WHERE effect.turn_id = ? AND effect.model_step = ? AND effect.position = ?""",
        (turn_id, model_step, position),
    ).fetchone()
    if row is None:
        return None
    return dict(row)


def send_managed(
    db: sqlite3.Connection,
    acceptance: MessageAcceptance,
    abilities: AbilityAccess,
    project: str,
    address: ManagedCallAddress,
    arguments: dict,
) -> tuple[dict[str, str], bool]:
    """提交事务内重新核对领取、授权和逻辑调用，再原子记录消息和回执。"""
    run = AgentRun(address.agent_id, address.instance_id)
    target = BranchTarget(arguments["target_agent_id"], arguments["branch_id"])
    kind = MessageKind(arguments.get("kind", "request"))
    with transaction(db):
        require_run(db, run)
        turn = read_turn(db, run.agent_id, address.turn_id)
        delivery = turn.delivery
        room = turn.message.room
        if (
            delivery.state != DeliveryState.PROCESSING
            or not delivery.exclusive
            or address.generation != delivery.execution_generation
            or (address.instance_id, address.delivery_id, address.branch_id)
            != (delivery.instance_id, delivery.delivery_id, delivery.branch_id)
            or address.room_id != (room.room_id if room else None)
            or (room is not None and room.project_id != project)
        ):
            raise CoreError("STALE_DELIVERY", "定向发信的领取已经失效")
        key = (address.turn_id, address.model_step, address.position)
        intent = db.execute(
            """SELECT * FROM managed_tool_calls
               WHERE turn_id = ? AND model_step = ? AND position = ?""",
            key,
        ).fetchone()
        if (
            intent is None
            or intent["state"] not in ("running", "returned")
            or intent["execution_generation"] != address.generation
            or intent["binding_id"] != address.binding_id
            or intent["tool_ref"]
            != encode_tool_json(
                [DIRECTED_SEND.package, DIRECTED_SEND.version, DIRECTED_SEND.member]
            )
            or json.loads(intent["arguments"]) != arguments
        ):
            raise CoreError("STALE_TOOL_CALL", "定向发信不属于该逻辑调用")
        if not abilities.trusted_managed_effect(DIRECTED_SEND) or not any(
            tool.binding_id == address.binding_id and tool.ref == DIRECTED_SEND
            for tool in abilities.tools(run)
        ):
            raise CoreError("ABILITY_DENIED", "定向发信授权或绑定已撤销")
        for agent_id in (run.agent_id, target.agent_id):
            if (
                db.execute(
                    "SELECT 1 FROM project_agent_sources WHERE agent_id = ? AND project_id = ?",
                    (agent_id, project),
                ).fetchone()
                is None
            ):
                raise CoreError("AGENT_NOT_FOUND", "该 Project 下没有此 Agent")
        require_branch(db, target)
        if (
            db.execute(
                "SELECT room_id FROM action_chain_branches WHERE branch_id = ?",
                (target.branch_id,),
            ).fetchone()["room_id"]
            is not None
        ):
            raise CoreError("BRANCH_NOT_FOUND", "定向消息目标须为 Project 内的独立分支")
        if previous := effect_receipt(db, *key):
            return previous, False
        if delivery.pause_mode or intent["state"] != "running":
            raise CoreError("STALE_TOOL_CALL", "该调用已暂停或结算")
        accepted = acceptance.accept(
            Sender(run.agent_id, delivery.branch_id, turn.turn_id),
            (target,),
            Submission(uuid4().hex, arguments["text"]),
            kind,
        )
        recipient = accepted.turns[0]
        db.execute(
            "INSERT INTO managed_message_effects VALUES (?, ?, ?, ?)",
            (*key, recipient.message.message_id),
        )
        receipt = effect_receipt(db, *key)
        assert receipt is not None
        return receipt, True
