"""消息、房间与项目 Agent 读面动作的输出 VO 声明。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ghrah.entity.common import VO, JsonValue


def _list() -> list[dict[str, JsonValue]]:
    """构造独立的对象列表默认值。"""
    return []


def _object() -> dict[str, JsonValue]:
    """构造独立的扩展对象默认值。"""
    return {}


@dataclass(frozen=True, slots=True)
class MessageSendVO(VO):
    """消息发送回执。"""

    changed: bool = False
    message_id: str | None = None
    delivery_id: str | None = None
    status: str | None = None


@dataclass(frozen=True, slots=True)
class MessageGetVO(VO):
    """单条消息读取结果。"""

    message_id: str | None = None
    sender: str | None = None
    content: JsonValue = None
    status: str | None = None


@dataclass(frozen=True, slots=True)
class MessageSendFromVO(VO):
    """指定来源消息发送回执。"""

    changed: bool = False
    message_id: str | None = None
    delivery_id: str | None = None
    status: str | None = None


@dataclass(frozen=True, slots=True)
class MessageGetSentVO(VO):
    """已发送消息记录读取结果。"""

    message_id: str | None = None
    delivery_id: str | None = None
    status: str | None = None


@dataclass(frozen=True, slots=True)
class MessageCommitManagedVO(VO):
    """受管消息效果提交回执。"""

    changed: bool = False
    message_id: str | None = None
    status: str | None = None


@dataclass(frozen=True, slots=True)
class RoomMessageAppendVO(VO):
    """房间消息追加结果。"""

    changed: bool = False
    message_id: str | None = None
    room_id: str | None = None


@dataclass(frozen=True, slots=True)
class RoomTranscriptReadVO(VO):
    """房间对话记录读取结果。"""

    messages: list[dict[str, JsonValue]] = field(default_factory=_list)
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class RoomBranchCheckVO(VO):
    """房间分支检查结果。"""

    room_id: str | None = None
    branch_id: str | None = None
    valid: bool | None = None


@dataclass(frozen=True, slots=True)
class RoomHistoryArchiveVO(VO):
    """房间历史归档结果。"""

    changed: bool = False
    archive_id: str | None = None
    room_id: str | None = None


@dataclass(frozen=True, slots=True)
class RoomInputRespondVO(VO):
    """房间人工输入响应提交结果。"""

    changed: bool = False
    request_id: str | None = None
    status: str | None = None


@dataclass(frozen=True, slots=True)
class RoomModelAttachmentVO(VO):
    """模型请求引用的房间附件内容。"""

    blocks: list[dict[str, JsonValue]] = field(default_factory=_list)
    media_type: str | None = None
    content: JsonValue = None


@dataclass(frozen=True, slots=True)
class ProjectAgentModelVO(VO):
    """项目 Agent 模型端点与配置修订。"""

    agent_id: str | None = None
    model_endpoint: str | None = None
    config_revision: int | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentUsageVO(VO):
    """项目 Agent 模型用量统计。"""

    agent_id: str | None = None
    usage: dict[str, JsonValue] = field(default_factory=_object)


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchTranscriptVO(VO):
    """项目 Agent 分支对话记录。"""

    branch_id: str | None = None
    messages: list[dict[str, JsonValue]] = field(default_factory=_list)
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentChainBranchesVO(VO):
    """项目 Agent 分支目录页。"""

    items: list[dict[str, JsonValue]] = field(default_factory=_list)
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentChainHistoryVO(VO):
    """项目 Agent 链历史节点页。"""

    items: list[dict[str, JsonValue]] = field(default_factory=_list)
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentChainNodeVO(VO):
    """链上单个节点及其执行引用。"""

    node_id: str | None = None
    node: dict[str, JsonValue] = field(default_factory=_object)
    diagnostics: list[dict[str, JsonValue]] = field(default_factory=_list)


@dataclass(frozen=True, slots=True)
class ProjectAgentChainTopologyVO(VO):
    """链拓扑及真实祖先路径。"""

    branches: list[dict[str, JsonValue]] = field(default_factory=_list)
    nodes: list[dict[str, JsonValue]] = field(default_factory=_list)


@dataclass(frozen=True, slots=True)
class ProjectAgentChainTurnVO(VO):
    """链上轮次、触发消息与执行步骤。"""

    turn_id: str | None = None
    turn: dict[str, JsonValue] = field(default_factory=_object)
    steps: list[dict[str, JsonValue]] = field(default_factory=_list)


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityListVO(VO):
    """项目 Agent 成员池的可见、绑定与版本状态。"""

    agent_id: str | None = None
    members: list[dict[str, JsonValue]] = field(default_factory=_list)


@dataclass(frozen=True, slots=True)
class AgentAbilityUpdateMembersVO(VO):
    """项目 Agent 成员绑定整体更新结果。"""

    changed: bool = False
    agent_id: str | None = None
    members: list[dict[str, JsonValue]] = field(default_factory=_list)


@dataclass(frozen=True, slots=True)
class ProjectAgentChainForkVO(VO):
    """分支派生或创建结果。"""

    changed: bool = False
    branch_id: str | None = None
    name: str | None = None
    init_node_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchConfigurationVO(VO):
    """项目 Agent 分支配置快照。"""

    agent_id: str | None = None
    branch_id: str | None = None
    configuration: dict[str, JsonValue] = field(default_factory=_object)


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchConfigureVO(VO):
    """项目 Agent 分支配置修改结果。"""

    changed: bool = False
    branch_id: str | None = None
    configuration: dict[str, JsonValue] = field(default_factory=_object)


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchUpdateVO(VO):
    """项目 Agent 分支元数据修改结果。"""

    changed: bool = False
    branch_id: str | None = None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentTurnPauseVO(VO):
    """轮次暂停请求处理结果。"""

    changed: bool = False
    turn_id: str | None = None
    state: str | None = None
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentTurnResumeVO(VO):
    """轮次恢复请求处理结果。"""

    changed: bool = False
    turn_id: str | None = None
    state: str | None = None
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentTurnAbortVO(VO):
    """轮次中止请求处理结果。"""

    changed: bool = False
    turn_id: str | None = None
    state: str | None = None
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchCompactVO(VO):
    """分支压缩请求受理结果。"""

    changed: bool = False
    branch_id: str | None = None
    request_id: str | None = None
    status: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchCompactionStatusVO(VO):
    """分支压缩请求及摘要版本状态。"""

    branch_id: str | None = None
    request_id: str | None = None
    status: str | None = None
    summaries: list[dict[str, JsonValue]] = field(default_factory=_list)


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchDefaultVO(VO):
    """项目 Agent 默认分支或指定分支核对结果。"""

    agent_id: str | None = None
    branch_id: str | None = None
    default_branch_id: str | None = None
    head: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchDirectoryVO(VO):
    """项目 Agent 分支目录页。"""

    items: list[dict[str, JsonValue]] = field(default_factory=_list)
    next_cursor: str | None = None
    branch_id: str | None = None


__all__ = [name for name in globals() if name.endswith("VO")]
