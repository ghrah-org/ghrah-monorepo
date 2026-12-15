"""验证模板无关的装配 Agent 使用完整能力成员快照运行。"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from runpy import run_path

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.execution.trust import ExecutablePin
from ghrah.ability.package.digest import collect_files, tree_digest
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.agents.management import AgentManagement
from ghrah.agents.model_usage import MeteredReply
from ghrah.agents.turn_executor import TurnSignal
from ghrah.agents.turn_state import ToolCall, ToolResult
from ghrah.chat.actor import Message
from ghrah.communication.records import BranchTarget
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah_core.agent_management import AgentProvider

install_fixture = run_path(str(Path(__file__).parent / "fixtures/install_ability.py"))[
    "install_fixture"
]

RENDER = "example.report.render"
GUIDE = "example.report.report-guide"
PACKAGE = "example.report"


def _members(version: str = "0.1.0", *, conversation: bool = False) -> list[dict[str, str]]:
    members = [
        {"package": PACKAGE, "version": version, "member": "render", "type": "operation"},
        {"package": PACKAGE, "version": version, "member": "report-guide", "type": "skill"},
    ]
    if conversation:
        members.append(
            {
                "package": "ghrah.core",
                "version": "0.1.0",
                "member": "conversation",
                "type": "operation",
            }
        )
    return members


class Model:
    managed_tool_calls = supports_tool_calls = supports_conversation = True

    def __init__(self, name: str) -> None:
        self.name, self.inputs, self.tools, self.steps = name, [], [], 0

    async def step_for_turn(self, inputs, tools, call_id):
        self.steps += 1
        self.inputs.extend(inputs)
        self.tools = [tool.name for tool in tools]
        if isinstance(inputs[-1], Message):
            return MeteredReply(
                call_id,
                "test",
                "model",
                None,
                None,
                None,
                (ToolCall("render-call", self.name, {"text": "hello"}),),
            )
        assert any(isinstance(item, ToolResult) for item in inputs)
        return "已完成"


async def test_assembly_create_persists_raw_members_without_legacy_grants(tmp_path):
    database, root = tmp_path / "core.db", tmp_path / "packages"
    path = install_fixture(root, "0.1.0")
    pins = frozenset(
        {
            ExecutablePin(
                ToolRef("example.report", "0.1.0", "render"), tree_digest(collect_files(path))
            )
        }
    )
    with (
        open_core(database) as core,
        closing(AbilityLibrary(core, root, core_tools, python_readonly=pins)) as library,
    ):
        management = AgentManagement(core, library)
        provider = AgentProvider(core, management, None, None)
        arguments = {
            "request_id": "assembly-one",
            "name": "渲染助手",
            "members": _members(),
            "system_prompt": "使用装配能力",
        }
        with pytest.raises(CoreError) as denied:
            await provider.invoke("host", "agent_assembly_create", arguments, permissions=set())
        assert denied.value.code == "ACCESS_DENIED"
        result = await provider.invoke(
            "host", "agent_assembly_create", arguments, permissions={"ability_grant"}
        )
        assert result.reported_effect == "EFFECT_OCCURRED"
        created = result.value
        assert created["agent_id"]
        assert [item["member"] for item in created["members"]] == [RENDER, GUIDE]
        raw = created["members"][0]
        assert raw["namespace"] == "example"
        assert raw["data"]["input_schema"]["required"] == ["text"]
        assert "axes" not in raw and "binding" not in raw

        again = await provider.invoke(
            "host", "agent_assembly_create", arguments, permissions={"ability_grant"}
        )
        assert again.reported_effect == "NO_EFFECT"
        assert again.value["agent_id"] == created["agent_id"]

        with closing(sqlite3.connect(database)) as db:
            stored = db.execute(
                "SELECT members FROM agents WHERE agent_id = ?", (created["agent_id"],)
            ).fetchone()[0]
            snapshot = json.loads(stored)
            assert [item["member"] for item in snapshot] == created["members"]
            assert [
                (item["ref"]["package"], item["ref"]["version"], item["ref"]["member"])
                for item in snapshot
            ] == [
                ("example.report", "0.1.0", "render"),
                ("example.report", "0.1.0", "report-guide"),
            ]
            for table in ("ability_grants", "tool_bindings"):
                assert (
                    db.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE agent_id = ?", (created["agent_id"],)
                    ).fetchone()[0]
                    == 0
                )

        listed = await provider.invoke(
            "host", "agent_members", {"agent_id": created["agent_id"]}, permissions=set()
        )
        assert [item["granted"] for item in listed.value["members"]] == [True, True]
        assert [item["available"] for item in listed.value["members"]] == [True, True]
        assert [item["bound"] for item in listed.value["members"]] == [True, False]
        assert core.abilities.authorized_tools(created["agent_id"])[0].name == "render"
        tool = core.abilities.authorized_tools(created["agent_id"])[0]
        with pytest.raises(CoreError, match="快照决定"):
            core.abilities.revoke(created["agent_id"], tool.ref)

        for entries in (
            [],
            [{**_members()[0], "axes": {"bind": True}}],
            [_members()[0], _members()[0]],
        ):
            bad = {**arguments, "request_id": f"bad-{len(entries)}", "members": entries}
            with pytest.raises(CoreError) as invalid:
                await provider.invoke(
                    "host", "agent_assembly_create", bad, permissions={"ability_grant"}
                )
            assert invalid.value.code == "INVALID_ARGUMENT"


async def test_versions_coexist_and_runtime_receives_skill_and_operation(tmp_path):
    database, root = tmp_path / "core.db", tmp_path / "packages"
    paths = [install_fixture(root, version) for version in ("0.1.0", "0.2.0")]
    pins = frozenset(
        ExecutablePin(
            ToolRef("example.report", path.name, "render"), tree_digest(collect_files(path))
        )
        for path in paths
    )
    with (
        open_core(database) as core,
        closing(AbilityLibrary(core, root, core_tools, python_readonly=pins)) as library,
    ):
        management = AgentManagement(core, library)
        created, _ = management.create_assembly(
            "host",
            request_id="versions",
            name="双版本",
            system_prompt="使用装配能力",
            members=[
                *_members("0.1.0", conversation=True),
                *_members("0.2.0"),
            ],
        )
        agent = created["agent_id"]
        tools = {tool.name: tool for tool in core.abilities.authorized_tools(agent)}
        assert len(tools) == 2 and "render" not in tools
        assert all(name.startswith("render__") for name in tools)
        context = core.abilities.assembly_skill_context(agent)
        assert context.count("<skill ") == 2 and "包内技能正文。" in context
        assert 'version="0.1.0"' in context and 'version="0.2.0"' in context

        branch = core.contexts.create_branch(agent, "对话", "create")[0]["branch_id"]
        run = core.agents.attach_run(agent, "assembly")
        target = BranchTarget(agent, branch)
        core.messages.accept_external("viewer", target, Submission("hello", "请渲染"))
        claim = core.claim_next(run, 1)
        assert claim is not None
        name = next(iter(tools))
        model = Model(name)
        turn = await core.run_claim(claim, model, TurnSignal())
        assert turn.reply is not None, turn.delivery.error
        assert turn.reply.text == "已完成"
        assert set(model.tools) == set(tools)
        system = next(
            item for item in model.inputs if isinstance(item, Message) and item.role == "system"
        )
        assert "使用装配能力" in system.text and "# 装配技能" in system.text
        result = next(item for item in model.inputs if isinstance(item, ToolResult))
        assert result.call_id == "render-call"
        assert model.steps == 2
        assert result.value in ({"text": "0.1.0hello"}, {"text": "0.2.0hello"})


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        ([{"version": "0.1.0", "member": RENDER}], "package"),
        ([{"package": PACKAGE, "version": "0.1.0", "member": "other.render"}], "属于"),
        (
            [
                {
                    "package": PACKAGE,
                    "version": "0.1.0",
                    "member": "example.report.x",
                    "type": "bogus",
                }
            ],
            "类型",
        ),
    ],
)
def test_member_reference_validation(entries, message):
    from ghrah.ability.package.member import MemberError
    from ghrah.agents.assembly_members import parse_members

    with pytest.raises(MemberError, match=message):
        parse_members(entries)
