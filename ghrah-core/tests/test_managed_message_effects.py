import asyncio
import sqlite3
from contextlib import closing
from dataclasses import asdict

import pytest
from ghrah.legacy.ability.records import (
    AbilityPackage,
    ToolRef,
    ToolSpec,
)
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.managed_effects import DIRECTED_SEND
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import (
    ToolCall,
    ToolResult,
)
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import (
    BranchTarget,
    TurnControlCommand,
)
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError

_DIALOGUE = ToolRef("ghrah.core", "0.1.0", "conversation")


@pytest.mark.parametrize("case", ["replay", "revoked", "late", "committed"])
async def test_message_effect_uses_logical_identity_and_live_generation(tmp_path, case):
    ready = asyncio.Event()
    proceed = asyncio.Event()
    committed = None
    source = None
    principal = "host"

    def commit(address, payload):
        return core.messages.send_managed(core.abilities, principal, address, payload)

    async def send(run, payload):
        nonlocal source, committed
        source = core.active_managed_call(run)
        if case in ("replay", "committed"):
            committed, created = commit(source, payload)
            assert created
            assert commit(source, payload) == (committed, False)
        ready.set()
        if case in ("revoked", "late", "committed"):
            await proceed.wait()
        if committed is not None:
            return committed
        return commit(source, payload)[0]

    class Model:
        managed_tool_calls = supports_tool_calls = supports_conversation = True

        async def step_for_turn(self, inputs, tools, call_id):
            if isinstance(inputs[-1], Message):
                assert [tool.name for tool in tools] == ["send"]
                return MeteredReply(
                    call_id,
                    "endpoint",
                    "model",
                    None,
                    None,
                    None,
                    (ToolCall("send-call", "send", arguments),),
                )
            assert isinstance(inputs[-1], ToolResult)
            if case in ("replay", "committed"):
                assert committed is not None and inputs[-1].value == committed
            if case == "revoked":
                assert inputs[-1].value == {"error": "ABILITY_DENIED"}
            if case == "late":
                assert inputs[-1].value == {"error": "TOOL_INTERRUPTED", "effect": "unknown"}
                with pytest.raises(CoreError) as failure:
                    commit(source, arguments)
                assert failure.value.code == "STALE_DELIVERY"
            return "完成"

    database = tmp_path / "core.db"
    with open_core(database) as core:
        core.abilities.catalog.install(
            AbilityPackage(
                DIRECTED_SEND.package,
                DIRECTED_SEND.version,
                (ToolSpec(DIRECTED_SEND.member, "发信", {"type": "object"}),),
            )
        )
        core.abilities.catalog.install(
            AbilityPackage(
                _DIALOGUE.package, _DIALOGUE.version, (ToolSpec(_DIALOGUE.member, "对话"),)
            )
        )
        core.abilities.replace_package_members(
            {DIRECTED_SEND: send}, (), conversations=(_DIALOGUE,), managed_effects=(DIRECTED_SEND,)
        )

        def create(name, owner=principal):
            return core.agents.create_once(
                principal=owner,
                request_id=name,
                name=name,
                fingerprint=name,
                template=AgentTemplate("worker", max_iterations=5, communication_timeout=10),
            )[0]

        sender = create("sender")
        receiver = create("receiver")
        source_context, _ = core.contexts.create_branch(sender, "发送分支", "source")
        source_session = source_context["branch_id"]
        recipient_context, _ = core.contexts.create_branch(receiver, "接收分支", "target")
        target = BranchTarget(receiver, recipient_context["branch_id"])
        address = BranchTarget(sender, source_session)
        arguments = {"target_agent_id": receiver, "branch_id": target.branch_id, "text": "内容"}
        for ref in (_DIALOGUE, DIRECTED_SEND):
            core.abilities.grant(sender, ref)
        binding = core.abilities.bind(sender, "send", DIRECTED_SEND)
        snapshot = core.contexts.configuration(sender, address.branch_id)
        ref = asdict(DIRECTED_SEND)
        core.contexts.configure(
            sender,
            address.branch_id,
            snapshot["head_node_id"],
            {
                **snapshot["configuration"],
                "abilities": [ref],
                "tool_mode": "override",
                "bindings": [{"name": "send", "ref": ref}],
            },
            "configure",
        )
        run = core.agents.attach_run(sender, "instance")
        core.messages.accept_external(
            "viewer",
            BranchTarget(sender, source_session),
            Submission("request", "发"),
        )
        claim = core.claim_next(run, 1)
        signal = TurnSignal()
        args = (address.branch_id, claim.turn.turn_id, claim.turn.delivery.delivery_id, 1)
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            task = tasks.create_task(core.run_claim(claim, Model(), signal))
            await ready.wait()
            if case == "revoked":
                core.abilities.revoke(sender, DIRECTED_SEND)
                core.abilities.grant(sender, DIRECTED_SEND)
                assert (
                    core.abilities.bind(sender, "send", DIRECTED_SEND).binding_id
                    != binding.binding_id
                )
                proceed.set()
            if case in ("late", "committed"):
                core.messages.controls.request(
                    sender,
                    TurnControlCommand(*args, "pause", run.instance_id),
                    "hard",
                )
                signal.hard_pause()
                assert (await task).delivery.state == "paused"
            else:
                assert (await task).reply.text == "完成"
        if case in ("late", "committed"):
            core.messages.controls.request(sender, TurnControlCommand(*args, "resume"), "resume")
            resumed = core.claim_next(run, 1)
            assert (await core.run_claim(resumed, Model(), TurnSignal())).reply.text == "完成"
        with closing(sqlite3.connect(database)) as db:
            effects = db.execute("SELECT message_id FROM managed_message_effects").fetchall()
            assert effects == ([(committed["message_id"],)] if committed else [])
            assert db.execute(
                "SELECT COUNT(*) FROM messages WHERE sender_id = ?", (sender,)
            ).fetchone() == (1 + int(committed is not None),)
