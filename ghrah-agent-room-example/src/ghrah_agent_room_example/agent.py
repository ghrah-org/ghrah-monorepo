"""装配固定 Agent 并通过 Kernel 提供 agents 与 messages 方案。"""

import asyncio
import os
import signal
import sqlite3
from contextlib import AsyncExitStack
from dataclasses import asdict
from pathlib import Path

from ghrah.legacy.chat.actor import (
    ActorAgent,
    Message,
    ModelError,
)
from ghrah.legacy.chat.session import (
    Chat,
    open_chat,
)
from ghrah.legacy.communication.submission import (
    InputError,
    Submission,
)
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker
from ghrah_subject.agent_runtime.models import open_model
from ghrah_subject.agent_runtime.settings import AgentSettings, ConfigurationError, load_settings

SCHEMES = [
    {"name": "agent", "contract": "ghrah.agents/v1", "actions": ["status"]},
    {"name": "message", "contract": "ghrah.messages/v1", "actions": ["append", "list"]},
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["ready"]},
]


class AgentconfModel:
    """在每轮推理前读取最新的模型配置。"""

    def __init__(self, settings: AgentSettings) -> None:
        self.settings = settings

    async def generate(self, messages: tuple[Message, ...]) -> str:
        """使用当前配置生成回复，将配置问题留在本轮。"""
        try:
            async with open_model(self.settings, {}) as model:
                return await model.generate(messages)
        except ConfigurationError as exc:
            raise ModelError("MODEL_CONFIGURATION_REQUIRED") from exc


async def _activate(stack: AsyncExitStack, config: dict) -> tuple[Chat, str | None]:
    try:
        settings = load_settings(Path(config["component_config"]))
        data_dir = Path(config["data_dir"]).resolve()
        async with AsyncExitStack() as setup:
            endpoint = None
            if config.get("model_mode", "agentconf") == "agentconf":
                model = AgentconfModel(settings)
                endpoint = settings.endpoint_name
            else:
                model = await setup.enter_async_context(open_model(settings, config))
            actor = ActorAgent(settings.name, settings.system_prompt, model)
            chat = await setup.enter_async_context(open_chat(actor, data_dir / "chat.sqlite3"))
            stack.push_async_callback(setup.pop_all().aclose)
            return chat, endpoint
    except (ConfigurationError, ValueError) as exc:
        raise ProviderFault("AGENT_STARTUP_FAILED", str(exc), effect="NO_EFFECT") from exc
    except (KeyError, TypeError, OSError, sqlite3.Error) as exc:
        raise ProviderFault(
            "AGENT_STARTUP_FAILED", "无法打开 Agent 数据根", effect="NO_EFFECT"
        ) from exc


async def run() -> None:
    """按受管进程生命周期启动和关闭 Agent。"""
    async with connect_worker() as worker, AsyncExitStack() as stack:
        config = worker.configuration
        identities = StaticIdentityConfig.from_dict(config["identities"])
        chat = None
        endpoint = None
        startup = asyncio.Lock()

        def open_resource(context: ProviderContext, path: str) -> dict:
            spec = provider.bound[context.scheme_id]
            if path != "/" or spec["name"] == "lifecycle":
                raise ProviderFault("NOT_FOUND", "Agent Runtime 资源不存在", effect="NO_EFFECT")
            try:
                grant = identities.grant(context.principal, "system", config["service_id"])
            except ValueError as exc:
                raise ProviderFault(
                    "ACCESS_DENIED", "调用者没有 Agent 授权", effect="NO_EFFECT"
                ) from exc
            actions = sorted(set(grant["allowed_actions"]) & set(spec["actions"]))
            if not actions:
                raise ProviderFault("ACCESS_DENIED", "调用者没有方案动作授权", effect="NO_EFFECT")
            grant["allowed_actions"] = actions
            return {
                "result": "opened",
                "provider_object_id": spec["name"],
                "actions": actions,
                "grant": grant,
            }

        async def invoke(context: ProviderContext, action: str, args: dict) -> ProviderResult:
            nonlocal chat, endpoint
            if action == "ready":
                if context.principal != config["administrator"]:
                    raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
                async with startup:
                    if chat is None:
                        chat, endpoint = await _activate(stack, config)
                        chat.task.add_done_callback(
                            lambda task: serve.cancel() if not task.cancelled() else None
                        )
                return ProviderResult({"agent_id": "default"}, "NO_EFFECT")
            if chat is None or chat.task.done():
                raise ProviderFault("PROVIDER_UNAVAILABLE", "Agent 尚未就绪", effect="NO_EFFECT")
            if action == "append":
                if not isinstance(args, dict) or set(args) != {"text", "client_request_id"}:
                    raise ProviderFault("INVALID_ARGUMENT", "消息参数不完整", effect="NO_EFFECT")
                try:
                    accepted = chat.append(Submission(args["client_request_id"], args["text"]))
                except InputError as exc:
                    raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
                except sqlite3.Error as exc:
                    raise ProviderFault("STORAGE_UNAVAILABLE", "消息受理失败") from exc
                return ProviderResult(
                    asdict(accepted), "EFFECT_OCCURRED" if accepted.created else "NO_EFFECT"
                )
            if args != {}:
                raise ProviderFault("INVALID_ARGUMENT", "当前查询无需参数", effect="NO_EFFECT")
            if action == "status":
                return ProviderResult({"agent_id": "default", **chat.status()}, "NO_EFFECT")
            snapshot = chat.list()
            if endpoint is not None:
                snapshot["model_endpoint"] = endpoint
            return ProviderResult(snapshot, "NO_EFFECT")

        provider = Provider(
            worker.endpoint,
            worker.enrollment,
            SCHEMES,
            open_handler=open_resource,
            invoke_handler=invoke,
        )
        serve = asyncio.create_task(provider.serve())
        loop = asyncio.get_running_loop()
        if os.name != "nt":
            loop.add_signal_handler(signal.SIGTERM, serve.cancel)
        try:
            await serve
        except asyncio.CancelledError:
            if chat is not None and chat.task.done() and not chat.task.cancelled():
                chat.task.result()
        finally:
            if os.name != "nt":
                loop.remove_signal_handler(signal.SIGTERM)


if __name__ == "__main__":
    asyncio.run(run())
