"""ghrah.core 0.3.0 的 run_script 宿主处理器。"""

from ghrah.legacy.ability.execution.invocation import HostedTool, HostInvocation
from ghrah.legacy.ability.execution.skill_process import run_script_process
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import JsonValue
from ghrah.legacy.ability.system_entries import exact_ref
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError


def handler(core: Core, library: AbilityLibrary) -> HostedTool:
    """构造执行已授权 Skill 脚本的宿主处理器。"""

    async def run_script(
        run: AgentRun, arguments: dict[str, JsonValue], invocation: HostInvocation
    ) -> JsonValue:
        ref = exact_ref(arguments["ref"])
        script, parameters = arguments["script"], arguments["arguments"]
        assert isinstance(script, str) and isinstance(parameters, dict)
        access = core.abilities
        if script not in access.skill_scripts(ref) or not access.explain(run.agent_id, ref).allowed:
            raise CoreError("ABILITY_DENIED", "没有该 Skill 脚本的有效执行许可")
        invocation.authorize()
        source = library.script_source(ref, script)
        return await run_script_process(source, parameters, invocation)

    return run_script
