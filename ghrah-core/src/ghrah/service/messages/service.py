"""消息域应用服务：校验调用者与消息地址，再驱动 Core 的消息事实。"""

from ghrah.entity import ActionOutcome
from ghrah.entity.messages import MAX_TARGETS
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier
from ghrah.service.messages.views import (
    BranchTarget,
    ManagedCallAddress,
    delivery_view,
    receipt_payload,
    sender,
    submission,
    turn_data,
)
from ghrah.service.messages.views import (
    kind as parse_kind,
)


class MessageService:
    """普通宿主只能向自己管理的 Agent 投递，Agent 发信还需有效运行身份。"""

    def __init__(self, core: Core) -> None:
        """持有 Core 的消息与 Agent 事实入口。"""
        self._core = core

    def send(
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
    ) -> ActionOutcome:
        """校验目标归属后向一个或多个分支投递同一消息。"""
        if not isinstance(targets, list) or not 1 <= len(targets) <= MAX_TARGETS:
            raise CoreError("INVALID_ARGUMENT", "接收目标数量无效")
        addresses = []
        for item in targets:
            if not isinstance(item, dict) or item.keys() != {"agent_id", "branch_id"}:
                raise CoreError("INVALID_ARGUMENT", "投递需要明确的 Agent 和分支")
            target = BranchTarget(**item)
            self._core.agents.require_owner(principal, target.agent_id)
            addresses.append(target)
        receipt = self._core.messages.accept_external_many(
            sender(principal),
            addresses,
            submission(client_request_id, text, blocks, purpose, target_turn_id),
            kind=parse_kind(kind),
        )
        return ActionOutcome(
            receipt_payload(receipt), "EFFECT_OCCURRED" if receipt.created else "NO_EFFECT"
        )

    def get(
        self,
        principal: str,
        *,
        message_id: str | None = None,
        delivery_id: str | None = None,
        turn_id: str | None = None,
    ) -> ActionOutcome:
        """读取外部发送者的一条消息及其投递，必要时可按投递过滤。"""
        turns = self._core.messages.external_message(
            sender(principal), message_id, delivery_id=delivery_id, turn_id=turn_id
        )
        # 批量投递的回复总大小可能超过单次 IPC 载荷，逐投递取正文。
        result = {
            "message_id": turns[0].message.message_id,
            "client_request_id": turns[0].message.client_request_id,
            "kind": turns[0].message.kind.value,
            "deliveries": [delivery_view(t) for t in turns],
        }
        if delivery_id is not None:
            identifier(delivery_id, "投递标识")
            turns = tuple(t for t in turns if t.delivery.delivery_id == delivery_id)
            if not turns:
                raise CoreError("MESSAGE_NOT_FOUND", "消息没有此投递")
        if len(turns) == 1:
            result["turn" if turns[0].turn_id else "delivery"] = turn_data(turns[0])
        return ActionOutcome(result, "NO_EFFECT")

    def send_from(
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
        allow_new: bool = True,
        purpose: str = "task",
        target_turn_id: str | None = None,
    ) -> ActionOutcome:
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
            submission(request_id, text, None, purpose, target_turn_id),
            kind=parse_kind(kind),
            allow_new=allow_new,
        )
        return ActionOutcome(
            receipt_payload(receipt), "EFFECT_OCCURRED" if receipt.created else "NO_EFFECT"
        )

    def commit(self, principal: str, *, address: dict, arguments: dict) -> ActionOutcome:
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
        return ActionOutcome(receipt, "EFFECT_OCCURRED" if created else "NO_EFFECT")

    def get_sent(
        self, principal: str, *, agent_id: str, instance_id: str, message_id: str
    ) -> ActionOutcome:
        """由活动实例按消息标识读取本 Agent 的持久回执。"""
        self._core.agents.require_owner(principal, agent_id)
        turns = self._core.messages.sent_message(AgentRun(agent_id, instance_id), message_id)
        return ActionOutcome({"turns": [turn_data(turn) for turn in turns]}, "NO_EFFECT")
