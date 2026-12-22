import asyncio
import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.component_tools import (
    ComponentAbility,
    ExecutorInstance,
)
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import (
    AbilityPackage,
    ToolRef,
    ToolSpec,
)
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import (
    ToolCall,
    ToolResult,
)
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError

DEFINITION = b"""
format: ghrah.ability-definition
schema_version: '1'
identity: {namespace: demo, name: tools, version: '0.1.0'}
title: Example component
description: Test the component Ability contract.
members:
  operations:
    echo:
      title: Echo
      description: Return a supplied value.
      entry: operations/echo.py
      input_schema:
        type: object
        properties: {value: {type: string}}
        required: [value]
        additionalProperties: false
      output_schema:
        type: object
        properties: {value: {type: string}}
        required: [value]
        additionalProperties: false
      execution: {mode: request, timeout_ms: 1000, cancellation: cooperative,
                  on_revoke: drain, retry: never}
"""
REF = ToolRef("demo.tools", "0.1.0", "echo")
SOURCE = ComponentAbility(
    REF.package,
    REF.version,
    f"sha256:{hashlib.sha256(DEFINITION).hexdigest()}",
    "demo.echo.service",
    "demo.echo/v1",
    (REF.member,),
)
FIRST = ExecutorInstance(SOURCE.principal, "echo-domain-1", 1)
SECOND = ExecutorInstance(SOURCE.principal, "echo-domain-2", 2)
DIALOGUE = ToolRef("ghrah.core", "0.1.0", "conversation")


def assert_error(code, action, *args):
    with pytest.raises(CoreError) as caught:
        action(*args)
    assert caught.value.code == code


class EchoHost:
    def __init__(self):
        self.calls = []
        self.block = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.invalid_output = False

    async def execute(self, ref, address, arguments, approval, authorize):
        assert approval is None
        authorize()
        self.calls.append((ref, address, arguments))
        if self.block:
            self.entered.set()
            await self.release.wait()
        if self.invalid_output:
            return {"not_a_string": True}
        return {"value": arguments["value"]}


def test_registration_checks_release_identity_and_admitted_executor(tmp_path):
    database = tmp_path / "core.db"
    host = EchoHost()
    with open_core(database) as core:
        registry = core.abilities.component_tools
        assert_error("ACCESS_DENIED", registry.register_definition, SOURCE, DEFINITION + b"\n")
        assert_error(
            "ACCESS_DENIED",
            registry.register_definition,
            replace(SOURCE, version="0.2.0"),
            DEFINITION,
        )
        assert_error(
            "ACCESS_DENIED",
            registry.register_definition,
            replace(SOURCE, package="ghrah.core"),
            DEFINITION,
        )
        assert registry.register_definition(SOURCE, DEFINITION)
        assert not registry.register_definition(SOURCE, DEFINITION)
        assert core.abilities.managed_declarable(REF)
        assert not core.abilities.trusted_managed(REF)
        assert_error(
            "ACCESS_DENIED", registry.register, FIRST, SOURCE.contract, (REF,), host.execute
        )
        assert_error("ACCESS_DENIED", registry.admit, replace(FIRST, principal="wrong-principal"))
        assert registry.admit(FIRST)
        assert not registry.admit(FIRST)
        assert_error(
            "ACCESS_DENIED",
            registry.register,
            replace(FIRST, domain_id="other-domain"),
            SOURCE.contract,
            (REF,),
            host.execute,
        )
        assert_error("ACCESS_DENIED", registry.register, FIRST, "wrong/v1", (REF,), host.execute)
        assert_error(
            "ACCESS_DENIED",
            registry.register,
            FIRST,
            SOURCE.contract,
            (REF, replace(REF, version="0.2.0")),
            host.execute,
        )
        assert not core.abilities.trusted_managed(REF)
        assert registry.register(FIRST, SOURCE.contract, (REF,), host.execute)
        assert not registry.register(FIRST, SOURCE.contract, (REF,), host.execute)
        assert core.abilities.trusted_managed(REF)
        assert registry.withdraw(FIRST)
        assert not registry.withdraw(FIRST)
        assert_error("STALE_REFERENCE", registry.admit, FIRST)
        assert_error(
            "ACCESS_DENIED", registry.register, FIRST, SOURCE.contract, (REF,), host.execute
        )

    with open_core(database) as core:
        registry = core.abilities.component_tools
        assert core.abilities.catalog.has_member(REF)
        assert not core.abilities.managed_declarable(REF)
        changed = DEFINITION.replace(b"Return a supplied value.", b"Change original definition.")
        for conflicting, raw in (
            (replace(SOURCE, digest=f"sha256:{hashlib.sha256(changed).hexdigest()}"), changed),
            (replace(SOURCE, principal="another-host"), DEFINITION),
        ):
            assert_error("ABILITY_VERSION_CONFLICT", registry.register_definition, conflicting, raw)
        assert registry.register_definition(SOURCE, DEFINITION)
        assert not core.abilities.trusted_managed(REF)
        assert registry.withdraw(SECOND)
        assert_error("STALE_REFERENCE", registry.admit, SECOND)
        assert_error("STALE_REFERENCE", registry.admit, FIRST)


def test_component_directory_keeps_definition_and_grants_across_executor_changes(tmp_path):
    host = EchoHost()
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        registry = core.abilities.component_tools
        assert registry.register_definition(SOURCE, DEFINITION)
        agent = core.agents.create("甲", "worker")
        core.abilities.grant(agent.agent_id, REF)
        member = library.member(REF)
        assert member["type"] == "operation" and member["member_source"] == "component"
        assert member["declarable"] and not member["executable"]
        assert library.member_status(REF, agent.agent_id) == "operation"

        for instance in (FIRST, SECOND):
            assert registry.admit(instance)
            assert registry.admitted(SOURCE.principal) == instance
            assert registry.register(instance, SOURCE.contract, (REF,), host.execute)
            assert library.member(REF)["executable"]
            assert registry.withdraw(instance)
            assert registry.admitted(SOURCE.principal) is None
            assert library.member(REF) == member
            assert library.member_status(REF, agent.agent_id) == "operation"

        core.abilities.revoke(agent.agent_id, REF)
        assert library.member_status(REF, agent.agent_id) is None
        assert library.member(REF) == member


def test_component_cannot_claim_version_registered_by_another_source(tmp_path):
    with open_core(tmp_path / "core.db") as core:
        catalog = core.abilities.catalog
        catalog.install(
            AbilityPackage(REF.package, REF.version, (ToolSpec("other", "Old source"),))
        )
        assert_error(
            "ABILITY_VERSION_CONFLICT",
            core.abilities.component_tools.register_definition,
            SOURCE,
            DEFINITION,
        )
        assert not catalog.has_member(REF)


class Loopback:
    managed_tool_calls = supports_tool_calls = supports_conversation = True

    def __init__(self, expected, *, arguments=None, before_call=None):
        self.expected = expected
        self.arguments = {"value": "sample"} if arguments is None else arguments
        self.before_call = before_call
        self.declaration = None

    async def step_for_turn(self, inputs, tools, call_id):
        if isinstance(inputs[-1], Message):
            assert len(tools) == 1
            tool = tools[0]
            self.declaration = (tool.name, tool.ref, tool.spec.parameters)
            if self.before_call is not None:
                self.before_call()
            return MeteredReply(
                call_id,
                "endpoint",
                "model",
                None,
                None,
                None,
                (ToolCall("echo-call", "echo", self.arguments),),
            )
        assert inputs[-1] == ToolResult("echo-call", self.expected)
        return "完成"


async def test_component_host_uses_real_turn_authorization_and_ledger(tmp_path):
    database = tmp_path / "core.db"
    host = EchoHost()
    with (
        open_core(database, templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        registry = core.abilities.component_tools
        registry.register_definition(SOURCE, DEFINITION)
        agent = core.agents.create("Agent", "worker").agent_id
        core.abilities.grant(agent, DIALOGUE)
        assert not core.abilities.explain(agent, REF).allowed
        core.abilities.grant(agent, REF)
        binding = core.abilities.bind(agent, "echo", REF)
        context, _ = core.contexts.create_branch(agent, "组件工具", "create")
        session = context["branch_id"]
        run = core.agents.attach_run(agent, "instance")

        async def roundtrip(key, model):
            target = BranchTarget(agent, session)
            core.messages.accept_external("viewer", target, Submission(key, "Echo"))
            claim = core.claim_next(run, 1)
            assert claim is not None
            assert (await core.run_claim(claim, model, TurnSignal())).reply.text == "完成"
            with closing(sqlite3.connect(database)) as db:
                row = db.execute(
                    "SELECT call_id, binding_id, tool_ref, result FROM managed_tool_calls "
                    "WHERE turn_id = ?",
                    (claim.turn.turn_id,),
                ).fetchone()
            assert row[:2] == ("echo-call", binding.binding_id)
            assert json.loads(row[2]) == [REF.package, REF.version, REF.member]
            assert json.loads(row[3]) == model.expected
            return claim

        offline = Loopback({"error": "TOOL_UNAVAILABLE"})
        target = BranchTarget(agent, session)
        pending = core.messages.accept_external(
            "viewer", target, Submission("offline", "Echo")
        ).turn
        with pytest.raises(CoreError) as missing:
            core.claim_next(run, 1)
        assert missing.value.code == "BOUND_MEMBER_MISSING"
        assert "demo.tools@0.1.0/demo.tools.echo（可执行实现未装配）" in str(missing.value)
        assert offline.declaration is None
        core.messages.abort(agent, pending.turn_id)

        registry.admit(FIRST)
        registry.register(FIRST, SOURCE.contract, (REF,), host.execute)
        online = Loopback({"value": "sample"})
        claim = await roundtrip("online", online)
        assert online.declaration[0:2] == ("echo", REF)
        ref, address, arguments = host.calls[0]
        assert (ref, arguments) == (REF, {"value": "sample"})
        assert (address.agent_id, address.instance_id, address.branch_id) == (
            agent,
            run.instance_id,
            claim.turn.delivery.branch_id,
        )
        assert address.room_id is None
        assert (address.turn_id, address.binding_id) == (claim.turn.turn_id, binding.binding_id)

        await roundtrip("bad-input", Loopback({"error": "INVALID_TOOL_ARGUMENTS"}, arguments={}))
        assert len(host.calls) == 1
        host.invalid_output = True
        await roundtrip("bad-output", Loopback({"error": "INVALID_TOOL_OUTPUT"}))
        host.invalid_output = False

        host.block = True
        async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
            model = Loopback({"error": "TOOL_UNAVAILABLE"})
            tasks.create_task(roundtrip("stale-result", model))
            await host.entered.wait()
            registry.admit(SECOND)
            assert not registry.withdraw(FIRST)
            replacement = EchoHost()
            registry.register(SECOND, SOURCE.contract, (REF,), replacement.execute)
            host.release.set()
        assert not replacement.calls
        await roundtrip("replacement", Loopback({"value": "sample"}))
        assert len(replacement.calls) == 1
        await roundtrip(
            "revoked",
            Loopback(
                {"error": "ABILITY_DENIED"}, before_call=lambda: core.abilities.revoke(agent, REF)
            ),
        )
        assert len(replacement.calls) == 1
        assert not core.abilities.explain(agent, REF).allowed
