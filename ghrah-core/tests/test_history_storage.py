"""存储内部列不影响执行历史、分支检查和冷热节点。"""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict

import pytest
from ghrah.agent_management import AgentProvider
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.service.management import AgentManagement
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from test_iteration_inputs import _session


class _Model:
    supports_conversation = True

    async def step(self, inputs, tools):
        return "完成"


@pytest.mark.parametrize("table", ["agent_events", "action_chain_nodes"])
async def test_storage_column_does_not_change_replay_or_archive(tmp_path, table):
    path = tmp_path / "history.db"

    def read(core):
        chains = core.action_chains
        history = core.history
        with chains.snapshot():
            events = history.events(agent_id=agent, through=end, limit=2)
            state = history.state(**main, through=end)
            node = chains.node(agent, head)
            settlement = chains.nodes.settlement(node, branch)
            assert settlement.kind == "turn_completed"
            assert events["next_after"] is not None
            rest = history.events(agent_id=agent, through=end, after=events["next_after"])
            assert rest["events"] and rest["next_after"] is None
            return (
                events,
                rest,
                state,
                history.state(agent_id=agent, branch_id=child, through=end),
                history.turn(**turn, through=end),
                history.iteration(**turn, iteration=0, through=end),
                chains.history(agent, branch),
                chains.history(agent, child),
                tuple(chains.nodes.ancestors(agent, head)),
                settlement,
                chains.inspection.turn(agent, branch, head, result.turn_id, None, None)[1],
            )

    with _session(path) as (core, target, run):
        result = await core.run_next(run, _Model())
        agent, branch = target.agent_id, target.branch_id
        main = asdict(target)
        turn = {**main, "turn_id": result.turn_id}
        head = core.history.state(**main)["head_node_id"]
        fork, _ = core.contexts.fork(agent, branch, head, "派生", "fork")
        child = fork["branch_id"]
        end = core.history.events(agent_id=agent)["through"]
        expected = read(core)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(f"ALTER TABLE {table} ADD COLUMN storage_note TEXT DEFAULT '内部备注'")
        assert read(core) == expected
        assert core.archives.seal_branch(agent, branch, "seal")
        assert read(core) == expected
    with open_core(path) as reopened:
        assert read(reopened) == expected


def test_event_cursor_can_split_a_batch_but_cannot_replace_its_cutoff(tmp_path):
    with _session(tmp_path / "history.db") as (core, target, _):
        agent = target.agent_id
        other = core.agents.create("乙", "worker").agent_id
        other_end = core.history.events(agent_id=other)["through"]
        child, _ = core.contexts.create_branch(agent, "旁支", "side")
        first = core.history.events(agent_id=agent, limit=1)
        end = first["through"]
        cursor = first["next_after"]
        assert cursor == first["events"][0]["position"]
        core.contexts.create_branch(agent, "后续分支", "later")
        rest = core.history.events(agent_id=agent, after=cursor, through=end)
        assert rest["events"][0]["batch_id"] == first["events"][0]["batch_id"]
        assert rest["events"][-1]["position"] == end > other_end > cursor
        assert rest["next_after"] is None
        assert all(event["agent_id"] == agent for event in rest["events"])
        assert core.history.events(agent_id=agent)["through"] > end
        for invalid in (cursor, other_end):
            with pytest.raises(CoreError) as error:
                core.history.events(agent_id=agent, through=invalid)
            assert error.value.code == "INVALID_ARGUMENT"
        with pytest.raises(CoreError) as error:
            core.history.state(**asdict(target), node_id=child["head_node_id"], through=end)
        assert error.value.code == "NODE_NOT_FOUND"


async def test_provider_preserves_history_fragments_and_ownership(tmp_path):
    path = tmp_path / "history.db"
    with (
        open_core(path) as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        management = AgentManagement(core, library)
        provider = AgentProvider(core, management, None, None)
        created, _ = management.create(
            "owner", request_id="one", name="甲", system_prompt="华" * 6200
        )
        agent = created["agent_id"]
        branch = asdict(core.messages.default_target(agent))
        action = "agent_history_state"

        async def page(principal="owner", **arguments):
            result = await provider.invoke(
                principal, action, branch | arguments, permissions={action}
            )
            assert result.reported_effect == "NO_EFFECT"
            return result.value

        original = core.history.state(**branch)
        first = await page()
        end = first["through"]
        assert first["offset"] == 0 and first["next_offset"] == 16000
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("ALTER TABLE action_chain_nodes ADD COLUMN storage_note TEXT")
        core.contexts.create_branch(agent, "后续分支", "later")
        assert await page(through=end) == first
        with pytest.raises(CoreError) as denied:
            await page("other", through=end, offset=16000)
        assert denied.value.code == "AGENT_NOT_FOUND"
        with pytest.raises(CoreError) as invalid:
            await page(offset=16000)
        assert invalid.value.code == "INVALID_ARGUMENT"
        second = await page(through=end, offset=16000)
        last = await page(through=end, offset=32000)
        assert second["next_offset"] == 32000 and last["next_offset"] is None
        chunks = (first, second, last)
        for index, chunk in enumerate(chunks):
            assert set(chunk) == {"through", "offset", "next_offset", "json_fragment"}
            assert chunk["through"] == end and chunk["offset"] == index * 16000
        assert json.loads("".join(chunk["json_fragment"] for chunk in chunks)) == original
