"""独立 Core 受管服务，提供能力登记和不依赖 Room 的 Agent 轮次。"""

import asyncio
import hashlib
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

import httpx2 as httpx
from ghrah.ability.records import ToolRef
from ghrah.agents.ask import ASK_KIND, ask_answers
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.turn_executor import TurnSignal
from ghrah.communication.records import BranchTarget, DeliveryState, TurnRecord
from ghrah.communication.submission import Submission
from ghrah.core import Core, open_core
from ghrah.errors import CoreError
from ghrah.persistence.action_chain_archive_maintenance import archive_maintenance
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .ability_management.service import SCHEME as ABILITY_SCHEME
from .ability_management.service import AbilityManagement
from .executor_registry import ACTION, ExecutorRegistry, fields, tool_ref
from .model import ChatModel

_READ_INPUT = "read_human_input"
_RESPOND_INPUT = "respond_human_input"
_LIFECYCLE = ("admit_executor", "withdraw_executor")
SCHEMES = [
    ABILITY_SCHEME,
    {
        "name": "runtime",
        "contract": "ghrah.core.runtime/v1",
        "actions": [
            "open_branch",
            "grant_tool",
            "bind_tool",
            "run_turn",
            "read_turn",
            "tool_configuration",
            _READ_INPUT,
            _RESPOND_INPUT,
        ],
    },
    {"name": "registry", "contract": "ghrah.core.executors/v1", "actions": [ACTION]},
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": list(_LIFECYCLE)},
]
_CONVERSATION = ToolRef("ghrah.core", "0.1.0", "conversation")


class Runtime:
    """运行一个由本 Core 持有的 Agent，等待同一轮次的持久回执。"""

    def __init__(self, core: Core, model: ChatModel, *, can_answer: bool) -> None:
        self.core, self.model = core, model
        agent = next(iter(core.agents.list()), None) or core.agents.create("Agent", "default")
        self._agent = agent.agent_id
        core.abilities.apply_template_grants(self._agent, [_CONVERSATION])
        self._run = core.agents.attach_run(self._agent, uuid4().hex)
        self._turns = asyncio.Lock()
        self._wake = asyncio.Event()
        self._can_answer = can_answer

    async def invoke(self, principal: str, action: str, args: dict) -> ProviderResult:
        """把受权 Scheme 请求投影到现有 Core 应用服务。"""
        match action:
            case "open_branch":
                args = fields(args, "name", "request_id")
                branch, changed = self.core.contexts.create_branch(
                    self._agent, args["name"], args["request_id"]
                )
                return ProviderResult(
                    {key: value for key, value in branch.items() if key != "agent_id"},
                    "EFFECT_OCCURRED" if changed else "NO_EFFECT",
                )
            case "grant_tool":
                ref = tool_ref(fields(args, "ref")["ref"])
                changed = self.core.abilities.grant(self._agent, ref)
                return ProviderResult(
                    {"changed": changed}, "EFFECT_OCCURRED" if changed else "NO_EFFECT"
                )
            case "bind_tool":
                args = fields(args, "ref", "name")
                ref = tool_ref(args["ref"])
                exists = args["name"] in {
                    tool.name
                    for tool in self.core.abilities.authorized_tools(
                        self._agent, defaults_only=True
                    )
                }
                binding = self.core.abilities.bind(self._agent, args["name"], ref)
                return ProviderResult(asdict(binding), "NO_EFFECT" if exists else "EFFECT_OCCURRED")
            case "run_turn":
                return await self._submit(
                    principal, fields(args, "branch_id", "request_id", "text")
                )
            case "read_turn":
                turn = self.core.messages.turn(self._agent, fields(args, "turn_id")["turn_id"])
                return ProviderResult(asdict(turn), "NO_EFFECT")
            case "read_human_input":
                args = fields(args, "branch_id", "turn_id")
                turn = self._input_turn(args["branch_id"], args["turn_id"])
                request = self.core.messages.human_inputs.latest(
                    self._agent, turn.delivery.branch_id, turn.turn_id, kind=ASK_KIND
                )
                return ProviderResult(request, "NO_EFFECT")
            case "respond_human_input":
                args = fields(args, "branch_id", "turn_id", "request_id", "answers")
                turn = self._input_turn(args["branch_id"], args["turn_id"])
                result, changed = self.core.messages.human_inputs.respond(
                    None,
                    self._agent,
                    turn.delivery.branch_id,
                    args["request_id"],
                    args["answers"],
                    kind=ASK_KIND,
                    normalize=ask_answers,
                    turn_id=args["turn_id"],
                )
                self._wake.set()
                return ProviderResult(result, "EFFECT_OCCURRED" if changed else "NO_EFFECT")
            case "tool_configuration":
                branch_id = fields(args, "branch_id")["branch_id"]
                self.core.action_chains.require_scope(self._agent, branch_id, None)
                result = self.core.contexts.configuration(self._agent, branch_id)
                return ProviderResult(
                    {key: value for key, value in result.items() if key != "agent_id"},
                    "NO_EFFECT",
                )
        raise CoreError("INVALID_ARGUMENT", "未知的 Core Runtime 操作")

    async def _submit(self, principal: str, args: dict) -> ProviderResult:
        sender = hashlib.sha256(principal.encode()).hexdigest()
        target = BranchTarget(self._agent, args["branch_id"])
        self.core.action_chains.require_scope(self._agent, target.branch_id, None)
        submission = Submission(args["request_id"], args["text"])
        async with self._turns:
            receipt = self.core.messages.accept_external(sender, target, submission)
            turn, changed = receipt.turn, receipt.created
            while turn.delivery.state in (DeliveryState.PENDING, DeliveryState.RESUME_QUEUED):
                if not await self._run_one():
                    break
                turn = self.core.messages.turn(self._agent, turn.turn_id)
                changed = True
            return ProviderResult(asdict(turn), "EFFECT_OCCURRED" if changed else "NO_EFFECT")

    def _input_turn(self, branch_id: str, turn_id: str) -> TurnRecord:
        turn = self.core.messages.turn(self._agent, turn_id)
        if turn.delivery.branch_id != branch_id or turn.message.room is not None:
            raise CoreError("NOT_FOUND", "该独立分支没有此人类输入请求")
        return turn

    async def _input_available(self, kind: str) -> bool:
        return kind == ASK_KIND and self._can_answer

    async def _run_one(self) -> bool:
        claim = self.core.claim_next(self._run, 1)
        if claim is None:
            return False
        await self.core.run_claim(
            claim, self.model, TurnSignal(), human_input=self._input_available
        )
        return True

    async def resume_waits(self) -> None:
        """处理待续轮次和到期输入，答复提交后可独立推进原调用。"""
        while True:
            self._wake.clear()
            async with self._turns:
                self.core.messages.human_inputs.maintain()
                while await self._run_one():
                    pass
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=1)
            except TimeoutError:
                pass


def _has_answer_channel(identities: StaticIdentityConfig, service: str) -> bool:
    subjects = {
        principal
        for scope in identities.scopes
        if scope.scope_id == "system"
        for principal in scope.subjects
    }
    groups = {group.group_id for group in identities.groups if subjects.intersection(group.members)}
    return any(
        rule.namespace_id == "system"
        and rule.resource == service
        and _RESPOND_INPUT in rule.actions
        and (rule.subject in subjects or rule.group in groups)
        for rule in identities.access
    )


async def run() -> None:
    """启动只持有 Core 数据的组件，复用 Kernel 的静态入口许可。"""
    async with (
        connect_worker() as worker,
        httpx.AsyncClient(timeout=30, trust_env=False) as client,
    ):
        config = worker.configuration
        identities = StaticIdentityConfig.from_dict(config["identities"])
        model = ChatModel(client, config["model_url"], config["model_name"])
        template = AgentTemplate("default", "core")
        database = Path(config["data_dir"]).resolve() / "core.sqlite3"
        with (
            open_core(database, templates=(template,)) as core,
            closing(AbilityManagement(core, config)) as abilities,
        ):
            runtime = Runtime(
                core, model, can_answer=_has_answer_channel(identities, config["service_id"])
            )
            registry = ExecutorRegistry(
                worker.caller, core.abilities.component_tools, config.get("executors", {})
            )

            def open_resource(context: ProviderContext, path: str) -> dict:
                spec = provider.bound[context.scheme_id]
                if path != "/" or spec["name"] == "lifecycle":
                    raise ProviderFault("NOT_FOUND", "Core 资源不存在", effect="NO_EFFECT")
                try:
                    grant = identities.grant(context.principal, "system", config["service_id"])
                except ValueError as exc:
                    raise ProviderFault("ACCESS_DENIED", str(exc), effect="NO_EFFECT") from exc
                allowed = sorted(set(grant["allowed_actions"]) & set(spec["actions"]))
                if not allowed:
                    raise ProviderFault(
                        "ACCESS_DENIED", "调用者没有方案动作授权", effect="NO_EFFECT"
                    )
                return {
                    "result": "opened",
                    "provider_object_id": spec["name"],
                    "actions": allowed,
                    "grant": {**grant, "allowed_actions": allowed},
                }

            async def invoke(context: ProviderContext, action: str, args: dict) -> ProviderResult:
                try:
                    if action in _LIFECYCLE:
                        if context.principal != config["administrator"]:
                            raise CoreError("ACCESS_DENIED", "需要系统管理权限")
                        return ProviderResult(
                            {"changed": registry.lifecycle(action, args)}, "NO_EFFECT"
                        )
                    if action == ACTION:
                        return ProviderResult(
                            {"changed": await registry.register(context, args)}, "NO_EFFECT"
                        )
                    if action in ABILITY_SCHEME["actions"]:
                        return await abilities.invoke(context, action, args)
                    return await runtime.invoke(context.principal, action, args)
                except CoreError as exc:
                    raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc

            provider = Provider(
                worker.endpoint,
                worker.enrollment,
                SCHEMES,
                open_handler=open_resource,
                invoke_handler=invoke,
            )
            async with asyncio.TaskGroup() as tasks:
                resume = tasks.create_task(runtime.resume_waits())
                try:
                    async with archive_maintenance(database, config.get("action_chain_archive")):
                        await provider.serve()
                finally:
                    resume.cancel()


if __name__ == "__main__":
    asyncio.run(run())
