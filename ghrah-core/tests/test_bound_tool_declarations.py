import json
import sqlite3
from contextlib import closing

from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import (
    ToolCall,
    ToolResult,
)
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core

DIALOGUE = ToolRef("ghrah.core", "0.1.0", "conversation")
SKILL = ToolRef("ghrah.ability-builder", "0.1.1", "ability-package-development-guide")
LEGACY_TOOLS = {
    "search": ToolRef("ghrah.core", "0.1.0", "search_tools"),
    "describe": ToolRef("ghrah.core", "0.1.0", "describe_tool"),
    "skill": ToolRef("ghrah.core", "0.1.0", "load_skill"),
}


def _reply(call_id, *calls):
    return MeteredReply(call_id, "test", "model", None, None, None, calls)


async def test_bound_legacy_core_members_are_declared_and_callable_via_managed_path(tmp_path):
    database = tmp_path / "core.db"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        library = AbilityLibrary(core, None, core_tools)
        try:
            agent = core.agents.create("Agent", "worker").agent_id
            tools = tuple(LEGACY_TOOLS.values())
            for ref in (*tools, DIALOGUE, SKILL):
                core.abilities.grant(agent, ref)
            for ref in tools:
                core.abilities.bind(agent, f"legacy_{ref.member}", ref)
            # 普通绑定不授予受管执行权。模拟明确将这三个旧入口登记为只读的宿主。
            assert not any(core.abilities.managed_declarable(ref) for ref in tools)
            core.abilities.replace_package_members(
                core_tools(core, library),
                (SKILL,),
                conversations=(DIALOGUE,),
                readonly=tools,
                skill_documents={SKILL: library.skill(agent, SKILL, None)["content"]},
            )
            branch = core.contexts.create_branch(agent, "旧成员声明", "create")[0]["branch_id"]
            target = BranchTarget(agent, branch)
            run = core.agents.attach_run(agent, "worker")

            class Model:
                managed_tool_calls = supports_tool_calls = supports_conversation = True

                async def step_for_turn(self, inputs, announced, call_id):
                    aliases = {tool.ref: tool.name for tool in announced}
                    assert set(aliases) == set(tools)
                    results = {
                        item.call_id: item.value for item in inputs if isinstance(item, ToolResult)
                    }
                    if not results:
                        return _reply(
                            call_id,
                            ToolCall("search", aliases[LEGACY_TOOLS["search"]], {}),
                            ToolCall(
                                "describe",
                                aliases[LEGACY_TOOLS["describe"]],
                                {"name": aliases[LEGACY_TOOLS["search"]]},
                            ),
                            ToolCall(
                                "skill",
                                aliases[LEGACY_TOOLS["skill"]],
                                {"full_name": SKILL.member},
                            ),
                        )
                    assert results["search"]["status"] == "empty"
                    assert results["describe"]["name"] == aliases[LEGACY_TOOLS["search"]]
                    assert "input_schema" in results["describe"]
                    assert results["skill"]["content"]
                    return "旧成员可用"

            delivery = core.messages.accept_external(
                "viewer", target, Submission("request", "调用旧成员")
            ).item
            assert delivery.turn_id is None
            claim = core.claim_next(run, 1)
            assert claim.turn.delivery.delivery_id == delivery.delivery.delivery_id
            finished = await core.run_claim(claim, Model(), TurnSignal())
            assert finished.reply is not None, finished.delivery.error
            assert finished.reply.text == "旧成员可用"
        finally:
            library.close()

    with closing(sqlite3.connect(database)) as db:
        rows = db.execute(
            "SELECT call_id, tool_ref, state FROM managed_tool_calls ORDER BY call_id"
        ).fetchall()
    assert {call_id: ToolRef(*json.loads(raw)) for call_id, raw, _state in rows} == LEGACY_TOOLS
    assert {state for _call_id, _raw, state in rows} == {"returned"}
