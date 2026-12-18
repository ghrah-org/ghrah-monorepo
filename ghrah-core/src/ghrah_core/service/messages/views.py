"""消息域的纯投影：提交内容、回执、轮次视图与调用者身份。"""

from hashlib import sha256

from ghrah_core.entity.messages import (
    ACTIONS,
    COMMIT,
    GET,
    GET_SENT,
    MAX_TARGETS,
    MOUNT,
    SEND,
    SEND_FROM,
)
from ghrah_core.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah_core.legacy.agents.service.management import turn_status
from ghrah_core.legacy.chat.content import block_text, content_blocks
from ghrah_core.legacy.communication.records import (
    BranchTarget,
    MessageBatchReceipt,
    MessageKind,
    TurnRecord,
)
from ghrah_core.legacy.communication.submission import Submission
from ghrah_core.legacy.errors import CoreError

__all__ = [
    "ACTIONS",
    "COMMIT",
    "GET",
    "GET_SENT",
    "MAX_TARGETS",
    "MOUNT",
    "SEND",
    "SEND_FROM",
    "BranchTarget",
    "ManagedCallAddress",
    "MessageBatchReceipt",
    "MessageKind",
    "Submission",
    "TurnRecord",
    "delivery_view",
    "receipt_payload",
    "sender",
    "submission",
    "turn_data",
]


def submission(client_request_id: str, text: str, blocks: list | None) -> Submission:
    """保留内容块顺序，纯文本和内容块只能提供一种。"""
    if blocks is None:
        return Submission(client_request_id, text)
    payload = content_blocks(blocks)
    if not payload or text != "":
        raise CoreError("INVALID_ARGUMENT", "请提交文本或内容块")
    return Submission(client_request_id, block_text(payload), payload)


def kind(kind_name: str) -> MessageKind:
    """只接受请求或通知这两种消息类别。"""
    if kind_name not in ("request", "notification"):
        raise CoreError("INVALID_ARGUMENT", "只能发送请求或通知")
    return MessageKind(kind_name)


def sender(principal: str) -> str:
    """把可能过长的调用主体转换为稳定的外部消息发送标识。"""
    return "caller-" + sha256(principal.encode()).hexdigest()


def delivery_view(turn: TurnRecord) -> dict:
    """投影一次投递的标识、目标和当前状态。"""
    return {
        "delivery_id": turn.delivery.delivery_id,
        "agent_id": turn.delivery.agent_id,
        "branch_id": turn.delivery.branch_id,
        "turn_id": turn.turn_id,
        "state": turn.delivery.control_state,
    }


def receipt_payload(receipt: MessageBatchReceipt) -> dict:
    """把批量回执投影为稳定的消息、投递顺序和轮次视图。"""
    message = receipt.turns[0].message
    return {
        "created": receipt.created,
        "message_id": message.message_id,
        "client_request_id": message.client_request_id,
        "deliveries": [delivery_view(turn) for turn in receipt.turns],
    }


def turn_data(turn: TurnRecord) -> dict:
    """读取单轮正文、发送来源、投递状态和关联回复。"""
    delivery, message = turn.delivery, turn.message
    reply = turn.reply
    return {
        **turn_status(turn),
        "sequence": str(delivery.sequence),
        "message_id": message.message_id,
        "sender_branch_id": message.sender_branch_id,
        "sender_turn_id": message.sender_turn_id,
        "client_request_id": message.client_request_id,
        "text": message.text,
        "blocks": [block.wire() for block in message.blocks],
        "submitted_at": delivery.submitted_at,
        "started_at": delivery.started_at,
        "finished_at": delivery.finished_at,
        "reply": {"message_id": reply.message_id, "text": reply.text} if reply else None,
    }
