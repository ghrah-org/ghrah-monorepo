"""运行正式 Subject 装配，仅以进程内调用代替 Kernel 传输，记录每次远程请求。"""

import asyncio
import sqlite3
import tomllib
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager, closing, nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from ghrah.ability_management.ability_api import AbilityApi
from ghrah.agent_management import AgentProvider
from ghrah.legacy.agents.service.management import AgentManagement
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.agent_manager import AgentManager
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah.project_runtime.room_messages import RoomMessages
from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.grants import GrantLifetime
from ghrah_kernel.integration.identity import (
    ResourceNamespace,
    ServiceAccessRule,
    StaticIdentityConfig,
    Subject,
)
from ghrah_kernel.kernel_client import CallResult
from ghrah_kernel.protocol import ErrorRecord
from ghrah_kernel.provider import ProviderFault
from ghrah_subject import __main__ as entry
from ghrah_subject.config import ENV_KEYS

ROOT = Path(__file__).resolve().parents[3]
BROWSER = ProviderContext(entry.OBSERVER, "session", None, "system", "project", "/browser")


def manifest(name: str) -> dict:
    """读取发行版或服务的原始声明。"""
    return tomllib.loads((ROOT / "examples" / name).read_text())


def _grants(edition: str) -> set[str]:
    return {
        action
        for rule in manifest(edition + ".toml")["access"]
        if rule.get("subject") == "observer" and rule["resource"] == "subject"
        for action in rule["actions"]
    }


def _managed_publication(distribution: dict) -> dict:
    integration = distribution["integrations"]["observer"]["subject"]
    service = manifest("subject-project-v2/services/subject.toml")
    feature = service["observer"][integration["feature"]]
    binding = distribution["services"]["subject"]["bindings"][integration["binding"]]
    assert binding["scheme"] == feature["scheme"]
    observer = distribution["services"][integration["target"]]
    return {
        "path": observer["bindings"][integration["register_binding"]]["path"],
        "target": integration["target"],
        "descriptor": {
            "target": binding["path"] + feature["resource"],
            "component": service["id"],
            "routes": list(feature["routes"].values()),
            **{k: feature[k] for k in ("node", "slots", "module")},
        },
    }


class SubjectHarness:
    """捕获生产入口，既可按浏览器身份调用，也可直接打开资源句柄。"""

    def __init__(
        self,
        sample,
        core: Core,
        management: AgentManagement,
        abilities: AbilityApi,
        patch: pytest.MonkeyPatch,
    ):
        self.sample = sample
        self.patch = patch
        self.messages = RoomMessages(core)
        self.agents = AgentProvider(core, management, None, None)
        self.branches = AgentManager(core, abilities, None).handlers()
        self.calls = []
        self.registrations = []
        self.caller = AsyncMock()
        self.caller.open.side_effect = self._open
        self.caller.call.side_effect = self._call
        self.caller.invoke.side_effect = self._invoke
        self.caller.wait.side_effect = lambda result: result
        self.caller.open_receipt.return_value = {"handle_id": "register", "domain_id": "web"}

    @staticmethod
    def _open(path, *, actions):
        (action,) = actions
        assert path == (
            "/observer"
            if action == "register"
            else "/scheme/message/default"
            if action.startswith("room_")
            else "/scheme/agent/default"
        )
        return action

    async def _call(self, handle, action, arguments):
        assert handle == action
        if action == "register":
            self.registrations.append(arguments)
            return {"registered": True, "changed": True}
        self.calls.append(action)
        try:
            if action == "project_agent_branch_default":
                return self.branches[action](**arguments).value
            return (
                await self.agents.invoke(SUBJECT_PRINCIPAL, action, arguments, permissions={action})
            ).value
        except CoreError as exc:
            raise RemoteError(ErrorRecord(exc.code, str(exc))) from exc

    def _invoke(self, handle, action, arguments, *, deadline):
        assert handle == action
        self.calls.append(action)
        try:
            result = self.messages.invoke(action, arguments)
        except CoreError as exc:
            value, effect, error = (
                None,
                "PROVIDER_REPORTED_NO_EFFECT",
                ErrorRecord(exc.code, str(exc)),
            )
        else:
            value, error = result.value, None
            effect = {
                "EFFECT_OCCURRED": "PROVIDER_REPORTED_EFFECT",
                "NO_EFFECT": "PROVIDER_REPORTED_NO_EFFECT",
            }[result.reported_effect]
        return CallResult("call", "COMPLETED", "DISPATCHED", effect, value, error)

    @asynccontextmanager
    async def running(
        self,
        *,
        basic: bool = False,
        chat: bool = True,
        managed: bool = False,
        revoke: tuple[str, ...] = (),
    ) -> AsyncIterator:
        """测试独立数据根中的入口，不运行删除恢复，保留待删除现场。"""
        edition = "subject-project" if basic else "subject-abilities"
        distribution = manifest(edition + ("-v2/distribution.toml" if managed else ".toml"))
        settings = distribution.get("settings", {}).get("subject", {})
        actions = _grants(edition) - set(revoke)
        observer = Subject("ghrah", "observer", "service")
        rule = ServiceAccessRule(
            "read-write", "system", "subject", tuple(sorted(actions)), subject=observer.ref
        )
        identities = StaticIdentityConfig(
            (observer,),
            (),
            (ResourceNamespace("system", observer.ref),),
            (),
            GrantLifetime("instance"),
            (rule,),
        )
        config = dict(
            service_id="subject",
            administrator="admin",
            identities=identities.to_dict(),
            data_dir=str(self.sample.path.parent),
            room_chat=chat and settings.get("room_chat", False),
            template_management=settings.get("template_management", False),
        )
        if not basic:
            config["agent_control"] = {"path": "unused", "token": "unused"}
        if managed:
            config["observer_publication"] = _managed_publication(distribution)
        worker = SimpleNamespace(
            configuration=config, caller=self.caller, endpoint=None, enrollment=None
        )
        ready, stop = asyncio.Event(), asyncio.Event()

        async def serve():
            ready.set()
            await stop.wait()

        provider = Mock(
            bound={name: {"name": name} for name in ("project", "agent-templates")}, serve=serve
        )
        factory = Mock(return_value=provider)
        with self.patch.context() as patch:
            for key in ENV_KEYS:
                patch.delenv(key, raising=False)
            patch.setattr(entry, "connect_worker", lambda **kwargs: nullcontext(worker))
            patch.setattr(entry, "Provider", factory)
            patch.setattr(entry.ProjectProtocol, "recover", AsyncMock(return_value=None))
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(entry.run())
                async with asyncio.timeout(5):
                    await ready.wait()
                self.open = factory.call_args.kwargs["open_handler"]
                self.invoke = factory.call_args.kwargs["invoke_handler"]
                self.payloads = factory.call_args.kwargs["rpc_payload_actions"]
                try:
                    yield self
                finally:
                    stop.set()

    async def publish(self, managed: bool) -> list[dict]:
        """提交浏览器登记，取出 Observer 接收的路由。"""
        result = await self.invoke(
            replace(BROWSER, principal="admin"),
            "publish_ui" if managed else "publish",
            {"observer_domain": "web", "generation": 1} if managed else {},
        )
        assert result.reported_effect == "EFFECT_OCCURRED"
        registration = self.registrations[-1]
        assert registration["target"] == "/scheme/project/default/browser"
        if managed:
            self.caller.open_receipt.assert_awaited_once_with("/observer", actions=["register"])
        return registration["routes"]

    def rows(self, sql: str, *params: object) -> list[tuple]:
        """从另一个只读连接核对已提交事实。"""
        with closing(sqlite3.connect(f"{self.sample.path.as_uri()}?mode=ro", uri=True)) as db:
            return db.execute(sql, params).fetchall()

    async def request(
        self,
        action: str,
        args: dict,
        *,
        changed: bool = False,
        calls: Sequence[str] = (),
        error: str | None = None,
        path: str = "/browser",
        revision: int = 0,
        room_id: str | None = None,
    ) -> dict:
        """检查每次调用的许可、远端轨迹、效果与 Room 修订增量。"""
        ctx = replace(BROWSER, provider_object_id=path)
        assert action in self.open(ctx, path)["actions"]
        key = room_id or args.get("room_id", self.sample.room)
        query = "SELECT revision FROM rooms WHERE room_id=?"
        before = self.rows(query, key)
        assert len(before) == 1
        start = len(self.calls)
        effect = "EFFECT_OCCURRED" if changed else "NO_EFFECT"
        if error:
            with pytest.raises(ProviderFault) as exc:
                await self.invoke(ctx, action, args)
            assert (exc.value.code, exc.value.effect) == (error, effect)
            value = {}
        else:
            result = await self.invoke(ctx, action, args)
            assert result.reported_effect == effect
            value = result.value
        assert self.calls[start:] == list(calls)
        assert self.rows(query, key) == [(v + revision,) for (v,) in before]
        return value

    async def join(self, *, revision: int = 0, scope: dict | None = None) -> dict:
        """显式添加已登记成员并检查唯一一次分支核对。"""
        return await self.request(
            "room_member_add",
            {**(scope or self.sample.target), "expected_revision": revision},
            calls=["project_agent_branch_default"],
            changed=True,
            revision=1,
        )
