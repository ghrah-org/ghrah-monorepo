"""约束 Agent 领域层按实体与服务分区，旧平铺模块不再保留。"""

from dataclasses import is_dataclass
from importlib.util import find_spec

from ghrah.legacy.agents.entity.creation_policy import CreationPolicy
from ghrah.legacy.agents.entity.directory import (
    AgentRecord,
    AgentRun,
    AgentTemplate,
)
from ghrah.legacy.agents.entity.execution import (
    ActiveCall,
    TurnExecution,
)
from ghrah.legacy.agents.entity.model_usage import (
    MeteredReply,
    TokenUsage,
)
from ghrah.legacy.agents.entity.tool_invocation import ManagedInvocation
from ghrah.legacy.agents.entity.turn_state import (
    ToolCall,
    ToolResult,
)
from ghrah.legacy.agents.service.directory import AgentDirectory
from ghrah.legacy.agents.service.errors import TurnStoppedError
from ghrah.legacy.agents.service.model_usage import ModelUsage
from ghrah.legacy.agents.service.ports import ToolModel
from ghrah.legacy.agents.service.tool_service import TurnToolService
from ghrah.legacy.agents.service.turn_service import TurnExecutor


def test_entities_and_services_are_separate_modules() -> None:
    assert is_dataclass(AgentTemplate)
    assert is_dataclass(AgentRecord)
    assert is_dataclass(AgentRun)
    assert is_dataclass(TurnExecution)
    assert is_dataclass(ActiveCall)
    assert is_dataclass(ToolCall)
    assert is_dataclass(ToolResult)
    assert is_dataclass(MeteredReply)
    assert is_dataclass(TokenUsage)
    assert is_dataclass(CreationPolicy)
    assert is_dataclass(ManagedInvocation)
    assert not is_dataclass(AgentDirectory)
    assert not is_dataclass(ModelUsage)
    assert not is_dataclass(TurnExecutor)
    assert not is_dataclass(TurnToolService)
    assert not is_dataclass(TurnStoppedError)


def test_data_entities_and_services_live_in_their_theme_packages() -> None:
    assert AgentTemplate.__module__ == "ghrah.legacy.agents.entity.directory"
    assert AgentRecord.__module__ == "ghrah.legacy.agents.entity.directory"
    assert AgentRun.__module__ == "ghrah.legacy.agents.entity.directory"
    assert TurnExecution.__module__ == "ghrah.legacy.agents.entity.execution"
    assert ActiveCall.__module__ == "ghrah.legacy.agents.entity.execution"
    assert TokenUsage.__module__ == "ghrah.legacy.agents.entity.model_usage"
    assert MeteredReply.__module__ == "ghrah.legacy.agents.entity.model_usage"
    assert CreationPolicy.__module__ == "ghrah.legacy.agents.entity.creation_policy"
    assert ManagedInvocation.__module__ == "ghrah.legacy.agents.entity.tool_invocation"
    assert AgentDirectory.__module__ == "ghrah.legacy.agents.service.directory"
    assert ModelUsage.__module__ == "ghrah.legacy.agents.service.model_usage"
    assert TurnExecutor.__module__ == "ghrah.legacy.agents.service.turn_service"
    assert TurnToolService.__module__ == "ghrah.legacy.agents.service.tool_service"
    assert ToolModel.__module__ == "ghrah.legacy.agents.service.ports"
    assert TurnStoppedError.__module__ == "ghrah.legacy.agents.service.errors"


def test_old_flat_modules_are_gone() -> None:
    for name in (
        "branch_tools",
        "directory",
        "model_usage",
        "turn_executor",
        "turn_state",
        "turn_execution",
    ):
        assert find_spec(f"ghrah.legacy.agents.{name}") is None
    assert find_spec("ghrah.legacy.agents.service.creation_policy") is None
