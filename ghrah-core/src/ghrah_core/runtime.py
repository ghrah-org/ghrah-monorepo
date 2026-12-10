"""独立 Core 受管服务，提供能力登记和不依赖 Room 的 Agent 轮次。"""

import asyncio
import hashlib
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

import httpx2 as httpx
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.turn_executor import TurnSignal
from ghrah.communication.records import DeliveryState
from ghrah.communication.submission import Submission
from ghrah.core import Core, open_core
from ghrah.errors import CoreError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .executor_registry import ACTION, ExecutorRegistry, fields, tool_ref
from .model import ChatModel

_LIFECYCLE = ("admit_executor", "withdraw_executor")
SCHEMES = [
    {
        "name": "runtime",
        "contract": "ghrah.core.runtime/v1",
        "actions": [
            "open_session",
            "grant_tool",
            "bind_tool",
            "run_turn",
            "read_turn",
            "tool_configuration",
        ],
    },
    {"name": "registry", "contract": "ghrah.core.executors/v1", "actions": [ACTION]},
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": list(_LIFECYCLE)},
]
_CONVERSATION = ToolRef("ghrah.core", "0.1.0", "conversation")


class Runtime:
    """运行一个由本 Core 持有的 Agent，等待同一轮次的持久回执。"""

    def __init__(self, core: Core, model: ChatModel) -> None:
        self.core, self.model = core, model
        agent = next(iter(core.agents.list()), None) or core.agents.create("Agent", "default")
        self._agent = agent.agent_id
        core.abilities.apply_template_grants(self._agent, [_CONVERSATION])
        self._run = core.agents.attach_run(self._agent, uuid4().hex)
        self._turns = asyncio.Lock()

    async def invoke(self, principal: str, action: str, args: dict) -> ProviderResult:
        """把受权 Scheme 请求投影到现有 Core 应用服务。"""
        match action:
            case "open_session":
                args = fields(args, "name", "request_id")
                session, changed = self.core.contexts.create(
                    self._agent, args["name"], args["request_id"]
                )
                return ProviderResult(session, "EFFECT_OCCURRED" if changed else "NO_EFFECT")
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
                    tool.name for tool in self.core.abilities.authorized_tools(self._agent)
                }
                binding = self.core.abilities.bind(self._agent, args["name"], ref)
                return ProviderResult(asdict(binding), "NO_EFFECT" if exists else "EFFECT_OCCURRED")
            case "run_turn":
                return await self._submit(
                    principal, fields(args, "session_id", "request_id", "text")
                )
            case "read_turn":
                turn = self.core.messages.turn(self._agent, fields(args, "turn_id")["turn_id"])
                return ProviderResult(asdict(turn), "NO_EFFECT")
            case "tool_configuration":
                session = fields(args, "session_id")["session_id"]
                target = self.core.messages.default_target(self._agent, session)
                result = self.core.contexts.configuration(self._agent, session, target.branch_id)
                return ProviderResult(result, "NO_EFFECT")
        raise CoreError("INVALID_ARGUMENT", "未知的 Core Runtime 操作")

    async def _submit(self, principal: str, args: dict) -> ProviderResult:
        sender = hashlib.sha256(principal.encode()).hexdigest()
        target = self.core.messages.default_target(self._agent, args["session_id"])
        submission = Submission(args["request_id"], args["text"])
        async with self._turns:
            receipt = self.core.messages.accept_external(sender, target, submission)
            turn, changed = receipt.turn, receipt.created
            while turn.delivery.state == DeliveryState.PENDING:
                claim = self.core.claim_next(self._run, 1)
                if claim is None:
                    break
                await self.core.run_claim(claim, self.model, TurnSignal())
                turn = self.core.messages.turn(self._agent, turn.turn_id)
                changed = True
            return ProviderResult(asdict(turn), "EFFECT_OCCURRED" if changed else "NO_EFFECT")


async def run() -> None:
    """启动只持有 Core 数据的组件，复用 Kernel 的静态入口许可。"""
    async with connect_worker() as worker, httpx.AsyncClient(timeout=30, trust_env=False) as client:
        config = worker.configuration
        identities = StaticIdentityConfig.from_dict(config["identities"])
        model = ChatModel(client, config["model_url"], config["model_name"])
        template = AgentTemplate("default", "core")
        with (
            open_core(Path(config["data_dir"]) / "core.sqlite3", templates=(template,)) as core,
            closing(
                AbilityLibrary(core, None, core_tools, builtin_packages=frozenset({"ghrah.core"}))
            ),
        ):
            runtime = Runtime(core, model)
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
            await provider.serve()


if __name__ == "__main__":
    asyncio.run(run())
