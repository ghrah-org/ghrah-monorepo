"""Core 路由动作的输出 VO 声明；每个动作对应唯一的不可变结果类型。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ghrah.entity.common import VO, JsonValue
from ghrah.entity.management_vos import *  # noqa: F403
from ghrah.entity.message_vos import *  # noqa: F403


def _list() -> list[dict[str, JsonValue]]:
    """构造独立的对象列表默认值。"""
    return []


def _object() -> dict[str, JsonValue]:
    """构造独立的扩展对象默认值。"""
    return {}


@dataclass(frozen=True, slots=True)
class CatalogListVO(VO):
    """能力目录分页成员及下一游标。"""

    items: list[dict[str, JsonValue]] = field(default_factory=_list)
    next_cursor: dict[str, JsonValue] | None = None


@dataclass(frozen=True, slots=True)
class CatalogGroupsVO(VO):
    """按能力包版本分组的能力目录。"""

    groups: list[dict[str, JsonValue]] = field(default_factory=_list)


@dataclass(frozen=True, slots=True)
class CatalogMemberVO(VO):
    """单个目录成员的契约与装配状态。"""

    package: str | None = None
    version: str | None = None
    member: str | None = None
    description: str | None = None
    parameters: dict[str, JsonValue] = field(default_factory=_object)


@dataclass(frozen=True, slots=True)
class CatalogProfileVO(VO):
    """单个能力包版本的配置档、校验与 MCP 快照。"""

    package: str | None = None
    version: str | None = None
    verify: dict[str, JsonValue] | None = None
    mcp: dict[str, JsonValue] | None = None


@dataclass(frozen=True, slots=True)
class CatalogReloadVO(VO):
    """能力目录重载结果。"""

    reloaded: bool = False
    package: str | None = None
    version: str | None = None
    problem: JsonValue = None
    package_digest: str | None = None


@dataclass(frozen=True, slots=True)
class CatalogImportStatusVO(VO):
    """当前导入事务的状态。"""

    changed: bool = False
    state: str | None = None
    import_id: str | None = None


@dataclass(frozen=True, slots=True)
class ImportBeginVO(VO):
    """能力包导入事务的创建结果。"""

    changed: bool = False
    import_id: str | None = None
    state: str | None = None


@dataclass(frozen=True, slots=True)
class ImportAppendVO(VO):
    """能力包导入块追加结果。"""

    changed: bool = False
    import_id: str | None = None
    offset: int | None = None


@dataclass(frozen=True, slots=True)
class ImportFinishVO(VO):
    """能力包导入完成后的安装结果。"""

    changed: bool = False
    package: str | None = None
    version: str | None = None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class ImportAbortVO(VO):
    """能力包导入事务的中止结果。"""

    changed: bool = False
    import_id: str | None = None
    aborted: bool | None = None


@dataclass(frozen=True, slots=True)
class AgentCreateVO(VO):
    """受管 Agent 创建结果。"""

    agent_id: str | None = None
    name: str | None = None
    config: dict[str, JsonValue] = field(default_factory=_object)


@dataclass(frozen=True, slots=True)
class AgentCreationGetVO(VO):
    """仅在已提交时公开身份和当前退役状态。"""

    request_id: str
    state: str
    agent_id: str | None = None
    retirement_state: str | None = None


@dataclass(frozen=True, slots=True)
class AgentGetVO(VO):
    """受管 Agent 的当前配置与运行状态。"""

    agent_id: str | None = None
    name: str | None = None
    config: dict[str, JsonValue] = field(default_factory=_object)
    members: list[dict[str, JsonValue]] = field(default_factory=_list)


@dataclass(frozen=True, slots=True)
class AgentConfigureVO(VO):
    """受管 Agent 基础配置修改结果。"""

    changed: bool = False
    agent_id: str | None = None
    config: dict[str, JsonValue] = field(default_factory=_object)


@dataclass(frozen=True, slots=True)
class AgentExecutionConfigureVO(VO):
    """受管 Agent 执行配置修改结果。"""

    changed: bool = False
    agent_id: str | None = None


@dataclass(frozen=True, slots=True)
class AgentBranchCreateVO(VO):
    """受管 Agent 分支创建结果。"""

    changed: bool = False
    branch_id: str | None = None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class AgentBranchConfigurationVO(VO):
    """受管 Agent 的分支配置读取结果。"""

    agent_id: str | None = None
    branch_id: str | None = None
    configuration: dict[str, JsonValue] = field(default_factory=_object)


@dataclass(frozen=True, slots=True)
class AgentBranchConfigureVO(VO):
    """受管 Agent 分支配置修改结果。"""

    changed: bool = False
    branch_id: str | None = None
    configuration: dict[str, JsonValue] = field(default_factory=_object)


@dataclass(frozen=True, slots=True)
class AgentStartVO(VO):
    """受管 Agent 启动结果。"""

    changed: bool = False
    agent_id: str | None = None
    state: str | None = None


@dataclass(frozen=True, slots=True)
class AgentStopVO(VO):
    """受管 Agent 停止结果。"""

    changed: bool = False
    agent_id: str | None = None
    state: str | None = None


@dataclass(frozen=True, slots=True)
class AgentRetireVO(VO):
    """受管 Agent 退役结果。"""

    changed: bool = False
    agent_id: str | None = None
    state: str | None = None


@dataclass(frozen=True, slots=True)
class AdmitVO(VO):
    """Agent 实例接纳结果。"""

    changed: bool = False
    agent_id: str | None = None


@dataclass(frozen=True, slots=True)
class WithdrawVO(VO):
    """Agent 实例撤回结果。"""

    changed: bool = False
    agent_id: str | None = None


@dataclass(frozen=True, slots=True)
class RegisterExecutorVO(VO):
    """执行器句柄登记结果。"""

    changed: bool = False
    revision: int | None = None
    refs: list[dict[str, str]] | None = None


@dataclass(frozen=True, slots=True)
class AdmitExecutorVO(VO):
    """执行器实例接纳结果。"""

    changed: bool = False


@dataclass(frozen=True, slots=True)
class WithdrawExecutorVO(VO):
    """执行器实例撤回结果。"""

    changed: bool = False


@dataclass(frozen=True, slots=True)
class PublishVO(VO):
    """Core 构件发布结果。"""

    url: str | None = None
    changed: bool = False


__all__ = [name for name in globals() if name.endswith("VO")]
