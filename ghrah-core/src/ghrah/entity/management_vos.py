"""能力授权、历史、轮次控制与人工输入动作的输出契约。"""

from dataclasses import dataclass

from ghrah.entity.common import VO


@dataclass(frozen=True, slots=True)
class AbilityBindVO(VO):
    """绑定工具名。"""

    binding_id: str | None = None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class AbilityBindingsVO(VO):
    """读取默认绑定。"""

    bindings: list | None = None
    version: str | None = None


@dataclass(frozen=True, slots=True)
class AbilityBindingsReplaceVO(VO):
    """替换默认绑定。"""

    bindings: list | None = None
    version: str | None = None


@dataclass(frozen=True, slots=True)
class AbilityGrantVO(VO):
    """授予能力。"""

    allowed: bool | None = None


@dataclass(frozen=True, slots=True)
class AbilityHostConfigureVO(VO):
    """配置受托宿主。"""

    enabled: bool | None = None


@dataclass(frozen=True, slots=True)
class AbilityInspectVO(VO):
    """检查能力授权。"""

    allowed: bool | None = None
    ref: dict | None = None


@dataclass(frozen=True, slots=True)
class AbilityMembersUpdateVO(VO):
    """更新实例成员。"""

    changed: bool | None = None


@dataclass(frozen=True, slots=True)
class AbilityRevokeVO(VO):
    """撤销能力。"""

    allowed: bool | None = None


@dataclass(frozen=True, slots=True)
class AbilityUnbindVO(VO):
    """解除工具名绑定。"""

    unbound: bool | None = None


@dataclass(frozen=True, slots=True)
class AgentHistoryEventsVO(VO):
    """查询历史事件。"""

    through: int | None = None
    offset: int | None = None
    json_fragment: str | None = None
    next_offset: int | None = None


@dataclass(frozen=True, slots=True)
class AgentHistoryIterationVO(VO):
    """查询历史迭代。"""

    through: int | None = None
    offset: int | None = None
    json_fragment: str | None = None
    next_offset: int | None = None


@dataclass(frozen=True, slots=True)
class AgentHistoryStateVO(VO):
    """查询历史状态。"""

    through: int | None = None
    offset: int | None = None
    json_fragment: str | None = None
    next_offset: int | None = None


@dataclass(frozen=True, slots=True)
class AgentHistoryTurnVO(VO):
    """查询历史轮次。"""

    through: int | None = None
    offset: int | None = None
    json_fragment: str | None = None
    next_offset: int | None = None


@dataclass(frozen=True, slots=True)
class AgentListVO(VO):
    """列出可授权的实例。"""

    items: list | None = None
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class AgentTurnAbortVO(VO):
    """终止轮次。"""

    turn_id: str | None = None
    branch_id: str | None = None


@dataclass(frozen=True, slots=True)
class AgentTurnCompletionVO(VO):
    """提交轮次完成回执。"""

    accepted: bool | None = None


@dataclass(frozen=True, slots=True)
class AgentTurnPauseVO(VO):
    """暂停轮次。"""

    turn_id: str | None = None
    branch_id: str | None = None


@dataclass(frozen=True, slots=True)
class AgentTurnResumeVO(VO):
    """继续轮次。"""

    turn_id: str | None = None
    branch_id: str | None = None


@dataclass(frozen=True, slots=True)
class DeclareAbilityVO(VO):
    """声明受托能力。"""

    changed: bool | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityBindVO(VO):
    """在项目内绑定工具名。"""

    binding_id: str | None = None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityGrantVO(VO):
    """在项目内授予能力。"""

    allowed: bool | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityRevokeVO(VO):
    """在项目内撤销能力。"""

    allowed: bool | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityUnbindVO(VO):
    """在项目内解除工具名绑定。"""

    unbound: bool | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityUpdateMembersVO(VO):
    """在项目内更新实例成员。"""

    changed: bool | None = None


@dataclass(frozen=True, slots=True)
class ReadHumanInputVO(VO):
    """读取待答问题。"""

    request: dict | None = None


@dataclass(frozen=True, slots=True)
class RespondHumanInputVO(VO):
    """提交人工回答。"""

    changed: bool | None = None
