"""通过受信调用身份投递消息及查询原发送者的回执。"""

from hashlib import sha256
from inspect import signature

from ghrah.agents.directory import AgentRun
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.management import turn_status
from ghrah.chat.content import block_text, content_blocks
from ghrah.communication.records import BranchTarget, DeliveryView, MessageBatchReceipt, MessageKind
from ghrah.communication.submission import Submission
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah.validation import identifier
from ghrah_kernel.provider import ProviderResult

from .independent_ask import READ_INPUT, RESPOND_INPUT, IndependentAsk

MOUNT = "/scheme/message/default"
SEND = "message_send"
GET = "message_get"
SEND_FROM = "message_send_from"
GET_SENT = "message_get_sent"
COMMIT = "message_commit_managed"
ACTIONS = (SEND, GET, SEND_FROM, GET_SENT, COMMIT, READ_INPUT, RESPOND_INPUT)
MAX_TARGETS = 32


def submission(
    client_request_id: str,
    text: str,
    blocks: list | None,
    purpose: str = "task",
    target_turn_id: str | None = None,
) -> Submission:
    """保留内容块顺序，纯文本和内容块只能提供一种。"""
    if blocks is None:
        return Submission(client_request_id, text, purpose=purpose, target_turn_id=target_turn_id)
    payload = content_blocks(blocks)
    if not payload or text != "":
        raise CoreError("INVALID_ARGUMENT", "请提交文本或内容块")
    return Submission(client_request_id, block_text(payload), payload, purpose, target_turn_id)


def _kind(kind: str) -> MessageKind:
    if kind not in ("request", "notification"):
        raise CoreError("INVALID_ARGUMENT", "只能发送请求或通知")
    return MessageKind(kind)


def _sender(principal: str) -> str:
    # Kernel 主体可能超过消息标识长度，调用参数不能覆盖它。
    return "caller-" + sha256(principal.encode()).hexdigest()


def _delivery(turn: DeliveryView) -> dict:
    return {
        "sequence": str(turn.delivery.sequence),
        "purpose": turn.delivery.purpose,
        "target_turn_id": turn.delivery.target_turn_id,
        "iteration": turn.delivery.iteration,
        "position": turn.delivery.position,
        "error": turn.delivery.error,
        "delivery_id": turn.delivery.delivery_id,
        "agent_id": turn.delivery.agent_id,
        "branch_id": turn.delivery.branch_id,
        "turn_id": turn.turn_id,
        "state": turn.delivery.control_state,
    }


def receipt_result(receipt: MessageBatchReceipt) -> ProviderResult:
    """返回确定的消息、投递顺序和实际消费归属，重试返回原标识。"""
    message = receipt.message
    return ProviderResult(
        {
            "created": receipt.created,
            "message_id": message.message_id,
            "client_request_id": message.client_request_id,
            "deliveries": [_delivery(turn) for turn in receipt.deliveries],
        },
        "EFFECT_OCCURRED" if receipt.created else "NO_EFFECT",
    )


def turn_data(turn: DeliveryView) -> dict:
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


class MessageProvider:
    """普通宿主只能向自己管理的 Agent 投递，Agent 发信还需有效运行身份。"""

    def __init__(self, core: Core, *, ask: IndependentAsk | None = None) -> None:
        self._core = core
        self._handlers = {
            SEND: self._send,
            GET: self._get,
            SEND_FROM: self._send_from,
            GET_SENT: self._get_sent,
            COMMIT: self._commit,
        }
        if ask is not None:
            self._handlers.update({READ_INPUT: ask.read, RESPOND_INPUT: ask.respond})

    def invoke(self, principal: str, action: str, arguments: dict) -> ProviderResult:
        """绑定可信主体，拒绝额外字段或缺失的消息地址。"""
        handler = self._handlers.get(action)
        if handler is None:
            raise CoreError("NOT_SUPPORTED", "该宿主没有装配此消息动作")
        try:
            signature(handler).bind(principal, **arguments)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "消息请求参数无效") from exc
        return handler(principal, **arguments)

    def _send(
        self,
        principal: str,
        *,
        targets: list[dict],
        client_request_id: str,
        text: str = "",
        blocks: list | None = None,
        kind: str = "request",
        purpose: str = "task",
        target_turn_id: str | None = None,
    ) -> ProviderResult:
        if not isinstance(targets, list) or not 1 <= len(targets) <= MAX_TARGETS:
            raise CoreError("INVALID_ARGUMENT", "接收目标数量无效")
        addresses = []
        for item in targets:
            if not isinstance(item, dict) or item.keys() != {"agent_id", "branch_id"}:
                raise CoreError("INVALID_ARGUMENT", "投递需要明确的 Agent 和分支")
            target = BranchTarget(**item)
            self._core.agents.require_owner(principal, target.agent_id)
            addresses.append(target)
        return receipt_result(
            self._core.messages.accept_external_many(
                _sender(principal),
                addresses,
                submission(client_request_id, text, blocks, purpose, target_turn_id),
                kind=_kind(kind),
            )
        )

    def _get(
        self,
        principal: str,
        *,
        message_id: str | None = None,
        delivery_id: str | None = None,
        turn_id: str | None = None,
    ) -> ProviderResult:
        turns = self._core.messages.external_message(
            _sender(principal), message_id, delivery_id=delivery_id, turn_id=turn_id
        )
        # 批量投递的回复总大小可能超过单次 IPC 载荷，逐投递取正文。
        result = {
            "message_id": turns[0].message.message_id,
            "client_request_id": turns[0].message.client_request_id,
            "kind": turns[0].message.kind.value,
            "deliveries": [_delivery(t) for t in turns],
        }
        if delivery_id is not None:
            identifier(delivery_id, "投递标识")
            turns = tuple(t for t in turns if t.delivery.delivery_id == delivery_id)
            if not turns:
                raise CoreError("MESSAGE_NOT_FOUND", "消息没有此投递")
        if len(turns) == 1:
            item = turns[0]
            result["turn" if item.turn_id else "delivery"] = turn_data(item)
        return ProviderResult(result, "NO_EFFECT")

    def _send_from(
        self,
        principal: str,
        *,
        agent_id: str,
        instance_id: str,
        target_agent_id: str,
        branch_id: str,
        request_id: str,
        text: str,
        kind: str = "request",
        purpose: str = "task",
        target_turn_id: str | None = None,
        allow_new: bool = True,
    ) -> ProviderResult:
        """从当前活跃领取确定来源，核验发件和收件 Agent 的归属。"""
        if type(allow_new) is not bool:
            raise CoreError("INVALID_ARGUMENT", "定向消息的类型或准入参数无效")
        self._core.agents.require_owner(principal, agent_id)
        self._core.agents.require_owner(principal, target_agent_id)
        target = BranchTarget(target_agent_id, branch_id)
        claim = self._core.messages.processing_claim(AgentRun(agent_id, instance_id))
        if claim is None:
            raise CoreError("STALE_DELIVERY", "发信需要当前实例已领取的轮次")
        receipt = self._core.messages.send_from(
            claim,
            (target,),
            Submission(request_id, text, purpose=purpose, target_turn_id=target_turn_id),
            kind=_kind(kind),
            allow_new=allow_new,
        )
        return receipt_result(receipt)

    def _commit(self, principal: str, *, address: dict, arguments: dict) -> ProviderResult:
        """提交宿主已确认范围的受管逻辑消息。"""
        if (
            not isinstance(arguments, dict)
            or not {"target_agent_id", "branch_id", "text"} <= arguments.keys()
            or not arguments.keys() <= {"target_agent_id", "branch_id", "text", "kind"}
            or arguments.get("kind", "request") not in ("request", "notification")
        ):
            raise CoreError("INVALID_ARGUMENT", "定向消息参数无效")
        receipt, created = self._core.messages.send_managed(
            self._core.abilities,
            principal,
            ManagedCallAddress.decode(address),
            arguments,
        )
        return ProviderResult(receipt, "EFFECT_OCCURRED" if created else "NO_EFFECT")

    def _get_sent(
        self, principal: str, *, agent_id: str, instance_id: str, message_id: str
    ) -> ProviderResult:
        """由活动实例按消息标识读取本 Agent 的持久回执。"""
        self._core.agents.require_owner(principal, agent_id)
        turns = self._core.messages.sent_message(AgentRun(agent_id, instance_id), message_id)
        return ProviderResult({"turns": [turn_data(turn) for turn in turns]}, "NO_EFFECT")
