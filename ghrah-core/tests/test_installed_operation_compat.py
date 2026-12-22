"""使用原始安装包验证受信 Operation 的导入兼容边界。"""

from contextlib import closing
from importlib import import_module
from pathlib import Path
from runpy import run_path

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.execution.trust import ExecutablePin
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.package.lock import read_lock
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from test_execution_sources import LOCAL
from test_package_host import _check_model_call

OLD_DIGEST = "sha256:7684b59adb3752731a12c9a961469efa5f87fcf5ad065d25a09cf510d3e605dc"
PYTHON = """from pydantic import BaseModel
from ghrah.types.results import ActionOutcome, ActionResult
from ._helper import PREFIX

class Input(BaseModel, extra="forbid"):
    text: str

class Output(BaseModel, extra="forbid"):
    text: str

async def execute(call, services):
    if call.arguments["text"] == "runtime":
        import os, sys
        return ActionResult(ActionOutcome.SUCCESS, {"text": f"{os.getpid()}:{id(sys)}"})
    if call.arguments["text"] == "call-id":
        return ActionResult(ActionOutcome.SUCCESS, {"text": call.tool_call_id})
    return ActionResult(ActionOutcome.SUCCESS, {"text": PREFIX + call.arguments["text"]})
"""


def _install(root: Path, source: str) -> ExecutablePin:
    fixture = run_path(str(Path(__file__).parent / "fixtures/install_ability.py"))
    path = fixture["install_fixture"](root, LOCAL.version, with_scripts=True, python_source=source)
    return ExecutablePin(LOCAL, read_lock(path.parent / "1.0.0.lock.yaml").package_digest)


@pytest.mark.parametrize("forwarded", [False, True], ids=["bound", "on-demand"])
async def test_original_python_package_preserves_call_identity(tmp_path, forwarded):
    pin = _install(tmp_path / "installed", PYTHON)
    assert pin == ExecutablePin(LOCAL, OLD_DIGEST)
    await _check_model_call(tmp_path, forwarded, pin)
    with pytest.raises(ModuleNotFoundError):
        import_module("ghrah.types.results")


async def test_guide_imports_resolve_to_live_types_only_inside_operation(tmp_path):
    declarations = """from ghrah.ability.execution.execution_services import ExecutionServices
from ghrah.ability.execution.invocation import OperationCall
"""
    source = declarations + PYTHON.replace(
        "    if call.arguments",
        "    assert type(call) is OperationCall and type(services) is ExecutionServices\n"
        "    if call.arguments",
        1,
    )
    pin = _install(tmp_path / "installed", source)
    await _check_model_call(tmp_path, False, pin)
    for name in (
        "ghrah.ability.execution.execution_services",
        "ghrah.ability.execution.invocation",
    ):
        with pytest.raises(ModuleNotFoundError):
            import_module(name)


async def test_loader_does_not_redirect_unrelated_legacy_modules(tmp_path):
    root = tmp_path / "installed"
    source = "from ghrah.ability.execution.loop_data import LoopData\n" + PYTHON
    pin = _install(root, source)
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, root, core_tools, python_readonly=frozenset({pin}))),
    ):
        agent = core.agents.create("助手", "worker").agent_id
        core.abilities.grant(agent, LOCAL)
        tool = core.abilities.bind(agent, "render", LOCAL)
        run = core.agents.attach_run(agent, "run")
        with pytest.raises(CoreError) as error:
            await core.abilities.execute(run, tool, {"text": "hello"})
        assert error.value.code == "TOOL_UNAVAILABLE"
        assert isinstance(error.value.__cause__, ModuleNotFoundError)
