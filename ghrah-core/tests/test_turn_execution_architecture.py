"""约束回合执行分区的依赖方向与旧导入路径兼容性。"""

from dataclasses import is_dataclass

from ghrah.agents import turn_executor as legacy
from ghrah.agents.turn_execution import (
    ActiveCall,
    ToolModel,
    TurnExecution,
    TurnExecutor,
    TurnStoppedError,
    TurnToolService,
)
from ghrah.agents.turn_execution.service.ports import ToolModel as CanonicalToolModel


def test_entities_and_services_are_separate_modules() -> None:
    assert is_dataclass(TurnExecution)
    assert is_dataclass(ActiveCall)
    assert not is_dataclass(TurnExecutor)
    assert not is_dataclass(TurnToolService)
    assert not is_dataclass(TurnStoppedError)
    assert ToolModel is CanonicalToolModel


def test_data_entities_and_services_live_in_their_theme_packages() -> None:
    assert TurnExecution.__module__ == "ghrah.agents.turn_execution.entity.execution"
    assert ActiveCall.__module__ == "ghrah.agents.turn_execution.entity.execution"
    assert TurnExecutor.__module__ == "ghrah.agents.turn_execution.service.turn_service"
    assert TurnToolService.__module__ == "ghrah.agents.turn_execution.service.tool_service"
    assert ToolModel.__module__ == "ghrah.agents.turn_execution.service.ports"


def test_legacy_module_reexports_canonical_services() -> None:
    assert legacy.TurnExecutor is TurnExecutor
    assert legacy.ToolModel is ToolModel
