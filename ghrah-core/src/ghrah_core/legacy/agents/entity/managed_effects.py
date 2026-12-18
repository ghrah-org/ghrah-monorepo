"""让受管工具将可信的轮次地址和逻辑调用位置传给效果宿主。"""

from dataclasses import asdict, dataclass

from ghrah_core.legacy.ability.records import ToolRef
from ghrah_core.legacy.communication.records import DeliveryClaim
from ghrah_core.legacy.errors import CoreError
from ghrah_core.legacy.validation import identifier

DIRECTED_SEND = ToolRef("ghrah.project_message", "0.1.0", "send")


@dataclass(frozen=True, slots=True)
class ManagedCallAddress:
    """记录本次宿主执行绑定的发送者、领取和逻辑调用。"""

    agent_id: str
    instance_id: str
    room_id: str | None
    branch_id: str
    delivery_id: str
    turn_id: str
    generation: int
    model_step: int
    position: int
    binding_id: str

    @classmethod
    def claimed(
        cls, claim: DeliveryClaim, model_step: int, position: int, binding_id: str
    ) -> ManagedCallAddress:
        """从可信领取和调用记录生成地址。"""
        turn = claim.turn
        delivery = turn.delivery
        return cls(
            claim.run.agent_id,
            claim.run.instance_id,
            turn.message.room.room_id if turn.message.room else None,
            delivery.branch_id,
            delivery.delivery_id,
            turn.turn_id,
            delivery.execution_generation,
            model_step,
            position,
            binding_id,
        )

    @classmethod
    def decode(cls, value: dict) -> ManagedCallAddress:
        """校验受信宿主端口转发的地址形状。"""
        try:
            address = cls(**value)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "缺少受管工具领取地址") from exc
        for key, item in asdict(address).items():
            if key in ("generation", "model_step", "position"):
                if type(item) is not int or not (0 if key == "position" else 1) <= item < 2**63:
                    raise CoreError("INVALID_ARGUMENT", "受管工具调用位置无效")
            elif key != "room_id" or item is not None:
                identifier(item, "受管工具领取地址")
        return address

    def wire(self) -> dict:
        """输出只经过宿主间受信端口的地址。"""
        return asdict(self)
