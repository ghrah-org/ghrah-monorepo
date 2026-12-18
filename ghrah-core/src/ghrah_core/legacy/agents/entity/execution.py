"""回合执行实体：执行器推进的可变工作区，以及工具调用期间的当前调用快照。"""

from dataclasses import dataclass

from ghrah_core.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah_core.legacy.agents.entity.managed_input import HumanInputPort
from ghrah_core.legacy.agents.entity.turn_state import ExecutionCheckpoint
from ghrah_core.legacy.communication.records import DeliveryClaim


@dataclass(frozen=True, slots=True)
class ActiveCall:
    """一次工具调用期间供工具侧读取的只读快照。"""

    claim: DeliveryClaim
    visible_text: str
    previous_text: str
    address: ManagedCallAddress | None = None


@dataclass(slots=True)
class TurnExecution:
    """一轮模型执行的实时工作区；由 ``TurnExecutor.execute`` 创建并交给 ``_generate`` 推进。"""

    claim: DeliveryClaim  # 领取快照：run/turn/configuration/checkpoint/tool_policy，更新用 replace
    state: ExecutionCheckpoint  # 可持久化检查点：输入、迭代数、回复、端点修订号与未压缩历史
    head: str  # 动作链当前头节点 ID，回复与工具步骤写入后需要推进
    human_input: HumanInputPort | None  # 人类输入探测回调；不启用问答时为 None
