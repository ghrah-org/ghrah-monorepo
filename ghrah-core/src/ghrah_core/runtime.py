"""待退役的单 Agent 入口，复用通用运行调度与能力登记。"""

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
from ghrah.agents.execution_policy import SlotLimits
from ghrah.agents.scheduler import AgentScheduler, RunExecution
from ghrah.chat.content import block_text, content_blocks
from ghrah.communication.records import BranchTarget, TurnRecord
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
from .executor_registry import ACTION, DECLARE, EXECUTOR_CONTROL, ExecutorRegistry, fields, tool_ref
from .host_artifacts import executor_publishers
from .model import ChatModel

_READ_INPUT = "read_human_input"
_RESPOND_INPUT = "respond_human_input"
SCHEMES = [
    {
        "name": "agent",
        "contract": "ghrah.core.agent/v1",
        "actions": ["agent_list", "open_branch", "read_turn"],
    },
    {
        **ABILITY_SCHEME,
        "actions": [
            *(action for action in ABILITY_SCHEME["actions"] if action != "agent_list"),
            "grant_tool",
            "bind_tool",
            "tool_configuration",
        ],
    },
    {
        "name": "message",
        "contract": "ghrah.core.message/v1",
        "actions": ["run_turn", _READ_INPUT, _RESPOND_INPUT],
    },
]
_CONVERSATION = ToolRef("ghrah.core", "0.1.0", "conversation")


class Runtime:
    """运行一个由本 Core 持有的 Agent，等待同一轮次的持久回执。"""

    def __init__(
        self, core: Core, model: ChatModel, scheduler: AgentScheduler, *, can_answer: bool
    ) -> None:
        self.core, self._scheduler = core, scheduler
        agent = next(iter(core.agents.list()), None) or core.agents.create("Agent", "default")
        self._agent = agent.agent_id
        core.abilities.apply_template_grants(self._agent, [_CONVERSATION])
        self._run = core.agents.attach_run(self._agent, uuid4().hex)
        self._can_answer = can_answer
        scheduler.start(self._run, RunExecution(core, model, human_input=self._input_available))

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
                return await self._submit(principal, args)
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
                self._scheduler.notify(self._agent)
                return ProviderResult(result, "EFFECT_OCCURRED" if changed else "NO_EFFECT")
            case "tool_configuration":
                branch_id = fields(args, "branch_id")["branch_id"]
                result = self.core.contexts.configuration(self._agent, branch_id)
                return ProviderResult(
                    {key: value for key, value in result.items() if key != "agent_id"},
                    "NO_EFFECT",
                )
        raise CoreError("INVALID_ARGUMENT", "未知的 Core Runtime 操作")

    async def _submit(self, principal: str, args: dict) -> ProviderResult:
        if isinstance(args, dict) and "blocks" in args:
            fields(args, "branch_id", "request_id", "blocks")
            blocks = content_blocks(args["blocks"])
            submission = Submission(args["request_id"], block_text(blocks), blocks)
        else:
            fields(args, "branch_id", "request_id", "text")
            submission = Submission(args["request_id"], args["text"])
        sender = hashlib.sha256(principal.encode()).hexdigest()
        target = BranchTarget(self._agent, args["branch_id"])
        receipt = self.core.messages.accept_external(sender, target, submission)
        turn = await self._scheduler.wait_delivery(self._run, receipt.item.delivery.delivery_id)
        return ProviderResult(asdict(turn), "EFFECT_OCCURRED" if receipt.created else "NO_EFFECT")

    def _input_turn(self, branch_id: str, turn_id: str) -> TurnRecord:
        turn = self.core.messages.turn(self._agent, turn_id)
        if turn.delivery.branch_id != branch_id or turn.message.room is not None:
            raise CoreError("NOT_FOUND", "该独立分支没有此人类输入请求")
        return turn

    async def _input_available(self, kind: str) -> bool:
        return kind == ASK_KIND and self._can_answer


async def _maintain_input(core: Core) -> None:
    while True:
        core.messages.human_inputs.maintain()
        await asyncio.sleep(1)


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
        connect_worker(
            accept_shared_mapping=True, rpc_payload_directions=("request", "result")
        ) as worker,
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
            async with asyncio.TaskGroup() as tasks:
                scheduler = AgentScheduler(core, tasks, SlotLimits(maximum=1))
                runtime = Runtime(
                    core,
                    model,
                    scheduler,
                    can_answer=_has_answer_channel(identities, config["service_id"]),
                )
                registry = ExecutorRegistry(
                    worker.caller, core.abilities.component_tools, executor_publishers(config)
                )

                def open_resource(context: ProviderContext, path: str) -> dict:
                    spec = provider.bound[context.scheme_id]
                    if path != "/":
                        raise ProviderFault("NOT_FOUND", "Core 资源不存在", effect="NO_EFFECT")
                    try:
                        grant = identities.grant(context.principal, "system", config["service_id"])
                    except ValueError as exc:
                        raise ProviderFault("ACCESS_DENIED", str(exc), effect="NO_EFFECT") from exc
                    allowed = sorted(
                        (set(grant["allowed_actions"]) & set(spec["actions"])).difference(
                            EXECUTOR_CONTROL
                        )
                    )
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

                async def invoke(
                    context: ProviderContext, action: str, args: dict
                ) -> ProviderResult:
                    try:
                        if action in EXECUTOR_CONTROL:
                            if context.principal != config["administrator"]:
                                raise CoreError("ACCESS_DENIED", "需要系统管理权限")
                            return ProviderResult(
                                {"changed": registry.lifecycle(action, args)}, "NO_EFFECT"
                            )
                        if action == DECLARE:
                            result = registry.declare(context, args)
                            return ProviderResult(
                                result, "EFFECT_OCCURRED" if result["changed"] else "NO_EFFECT"
                            )
                        if action == ACTION:
                            return ProviderResult(
                                await registry.register(context, args), "NO_EFFECT"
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
                    rpc_payload_actions={"message": {_RESPOND_INPUT: ["request"]}},
                )
                expiry = tasks.create_task(_maintain_input(core))
                try:
                    async with archive_maintenance(database, config.get("action_chain_archive")):
                        await provider.serve()
                finally:
                    expiry.cancel()
                    await scheduler.close()


if __name__ == "__main__":
    asyncio.run(run())
