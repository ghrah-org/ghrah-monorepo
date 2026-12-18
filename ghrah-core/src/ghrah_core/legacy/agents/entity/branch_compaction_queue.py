"""分支压缩与对话共用调度时使用的持久领取。"""

from dataclasses import dataclass

from ghrah_core.legacy.agents.entity.directory import AgentRun
from ghrah_core.legacy.agents.entity.model_options import ModelOptions


@dataclass(frozen=True, slots=True)
class BranchCompactionLease:
    """当前实例占有的一个分支压缩槽。"""

    run: AgentRun
    request_id: str
    branch_id: str
    expected_head: str
    model_endpoint: str | None
    model_options: ModelOptions = ModelOptions()
    communication_timeout: float = 300.0
