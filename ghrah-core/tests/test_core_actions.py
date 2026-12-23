"""核验 Core 声明契约、显式路由与 Kernel 宿主适配。"""

import tomllib
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ghrah.bootstrap import (
    CoreProviderHost,
    build_dispatcher,
    load_manifest,
    validate_contract,
)
from ghrah.entity.messages import MessageGetDTO
from ghrah.project_runtime.core_management import SCHEMES
from ghrah.project_runtime.model_contract import INPUT_ACTION
from ghrah.routing import (
    Action,
    Dispatcher,
    InvalidActionError,
    RouteNotRegisteredError,
)
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.mapping import MappingWindow
from ghrah_kernel.provider import ProviderFault


class _Abilities:
    """只提供路由构造所需界面的能力服务替身。"""

    catalog = access = members = importer = None

    async def import_action(self, owner, action, args):
        """占位的能力导入入口。"""
        raise NotImplementedError

    async def publish(self, caller, args):
        """占位的能力发布入口。"""
        raise NotImplementedError


def _dispatcher(publish_action: str = "publish", **overrides):
    """构造完整路由表而不启动任何服务。"""
    dependencies = {
        "caller": object(),
        "abilities": _Abilities(),
        "messages": SimpleNamespace(invoke=AsyncMock()),
        "room_messages": SimpleNamespace(invoke=AsyncMock()),
        "assets": SimpleNamespace(read=AsyncMock()),
        "agent_manager": None,
        "project_queries": None,
        "project_abilities": None,
        "require_owner": None,
        "managed_agents": SimpleNamespace(),
        "admissions": SimpleNamespace(admit=AsyncMock(), withdraw=AsyncMock()),
        "executor_service": SimpleNamespace(register=AsyncMock(), lifecycle=lambda *args: False),
        "identities": SimpleNamespace(grant=lambda *args: {}),
        "config": {"administrator": "admin"},
        "service": "core",
        "model_inputs": SimpleNamespace(publish=lambda *args: None),
    }
    dependencies.update(overrides)
    return build_dispatcher(**dependencies)


def _context(**overrides) -> ProviderContext:
    """构造最小 Kernel ProviderContext。"""
    values = {
        "principal": "admin",
        "session_id": "session",
        "caller_domain_id": "domain",
        "resolution_scope": None,
        "scheme_id": "agent",
        "provider_object_id": "agent",
    }
    values.update(overrides)
    return ProviderContext(**values)


def test_core_routes_cover_every_declared_action_once() -> None:
    dispatcher = _dispatcher()
    declared = {action for spec in SCHEMES for action in spec["actions"]}
    assert set(dispatcher.routes) == declared == {action.value for action in Action}
    assert len(dispatcher.routes) == len(Action)
    validate_contract(load_manifest(), SCHEMES, dispatcher.routes)


def test_publish_ui_is_only_a_wire_alias_of_canonical_publish() -> None:
    dispatcher = _dispatcher("publish_ui")
    host = CoreProviderHost(dispatcher, publish_action="publish_ui")
    lifecycle = next(spec for spec in host.provider_schemes(SCHEMES) if spec["name"] == "lifecycle")
    assert lifecycle["actions"] == ["publish_ui"]
    assert Action.PUBLISH in dispatcher.routes
    assert "publish_ui" not in {action.value for action in dispatcher.routes}


@pytest.mark.asyncio
async def test_unknown_core_action_is_rejected_by_dispatch_and_host() -> None:
    dispatcher = _dispatcher()
    with pytest.raises(InvalidActionError) as direct:
        await dispatcher.dispatch("not_an_action", SimpleNamespace(), {})
    assert direct.value.code == "NOT_SUPPORTED"
    with pytest.raises(ProviderFault, match="不支持的 Core 动作") as hosted:
        await CoreProviderHost(dispatcher).invoke(_context(), "not_an_action", {})
    assert hosted.value.code == "NOT_SUPPORTED"
    assert hosted.value.effect == "NO_EFFECT"


@pytest.mark.asyncio
async def test_missing_route_is_rejected_even_when_action_is_known() -> None:
    from ghrah.routing import (
        RouteSpec,
        build_routes,
    )

    partial = Dispatcher(build_routes([RouteSpec(Action.MESSAGE_GET, MessageGetDTO, AsyncMock())]))
    with pytest.raises(RouteNotRegisteredError) as error:
        await partial.dispatch("message_send", SimpleNamespace(), {})
    assert error.value.code == "NOT_SUPPORTED"


@pytest.mark.asyncio
async def test_host_maps_core_errors_and_storage_errors() -> None:
    import sqlite3

    from ghrah.legacy.errors import CoreError
    from ghrah.routing import (
        RouteSpec,
        build_routes,
    )

    async def failing(context, arguments):
        """模拟门面抛出的领域错误。"""
        raise CoreError("INVALID_ARGUMENT", "参数无效")

    dispatcher = Dispatcher(build_routes([RouteSpec(Action.MESSAGE_GET, MessageGetDTO, failing)]))
    with pytest.raises(ProviderFault) as fault:
        await CoreProviderHost(dispatcher).invoke(_context(), "message_get", {"message_id": "m1"})
    assert fault.value.code == "INVALID_ARGUMENT"
    assert fault.value.effect == "NO_EFFECT"

    async def broken_storage(context, arguments):
        """模拟底层 SQLite 故障。"""
        raise sqlite3.OperationalError("disk unavailable")

    dispatcher = Dispatcher(
        build_routes([RouteSpec(Action.MESSAGE_GET, MessageGetDTO, broken_storage)])
    )
    with pytest.raises(ProviderFault) as storage:
        await CoreProviderHost(dispatcher).invoke(_context(), "message_get", {"message_id": "m1"})
    assert storage.value.code == "STORAGE_UNAVAILABLE"
    assert storage.value.effect == "UNKNOWN"


@pytest.mark.asyncio
async def test_dispatcher_and_host_share_publish_facade_route() -> None:
    published = []

    async def publish(caller, args):
        """记录发布请求并返回显式效果。"""
        from ghrah_kernel.provider import ProviderResult

        published.append(args)
        return ProviderResult({"url": "http://example.test"}, "EFFECT_OCCURRED")

    abilities = _Abilities()
    abilities.publish = publish
    dispatcher = _dispatcher(abilities=abilities)
    host = CoreProviderHost(dispatcher, publish_action="publish_ui")
    result = await host.invoke(_context(principal="admin", scheme_id="lifecycle"), "publish_ui", {})
    assert result.value == {"url": "http://example.test"}
    assert result.reported_effect == "EFFECT_OCCURRED"
    assert published == [{}]


@pytest.mark.asyncio
async def test_host_map_input_dispatches_model_input_route() -> None:
    window = MappingWindow(3, True, "token")
    seen = []

    def publish(context, arguments, offset, target):
        """记录模型输入映射的门面调用。"""
        seen.append((context.provider_object_id, arguments, offset))
        target[:3] = b"abc"
        return window

    dispatcher = _dispatcher(model_inputs=SimpleNamespace(publish=publish))
    host = CoreProviderHost(dispatcher)
    target = memoryview(bytearray(8))
    mapped = host.map_input(_context(), "project_model_input", {"token": "t"}, 0, target)
    assert mapped == window
    assert bytes(target[:3]) == b"abc"
    assert seen == [("agent", {"token": "t"}, 0)]
    assert INPUT_ACTION == "project_model_input"


def test_host_map_input_rejects_other_actions_and_objects() -> None:
    host = CoreProviderHost(_dispatcher())
    with pytest.raises(ProviderFault) as wrong_action:
        host.map_input(_context(), "message_get", {}, 0, memoryview(bytearray()))
    assert wrong_action.value.code == "NOT_SUPPORTED"
    with pytest.raises(ProviderFault) as wrong_object:
        host.map_input(
            _context(provider_object_id="room"),
            "project_model_input",
            {},
            0,
            memoryview(bytearray()),
        )
    assert wrong_object.value.code == "NOT_SUPPORTED"


@pytest.mark.parametrize("action", ["agent_get", "agent_list"])
def test_contract_rejects_repeated_action_even_when_declarations_agree(action):
    manifest = load_manifest()
    schemes = deepcopy(SCHEMES)
    next(row for row in schemes if row["name"] == "ability")["actions"].append(action)
    manifest["providers"]["core-abilities"]["schemes"]["ability"]["actions"].append(action)
    with pytest.raises(ValueError, match=f"重复.*{action}"):
        validate_contract(manifest, schemes, _dispatcher().routes)


def test_contract_rejects_public_enum_missing_from_declarations_and_routes():
    manifest = load_manifest()
    schemes = deepcopy(SCHEMES)
    next(row for row in schemes if row["name"] == "ability")["actions"].remove("agent_list")
    manifest["providers"]["core-abilities"]["schemes"]["ability"]["actions"].remove("agent_list")
    routes = dict(_dispatcher().routes)
    del routes[Action.AGENT_LIST]
    with pytest.raises(ValueError, match="agent_list"):
        validate_contract(manifest, schemes, routes)


def test_publish_alias_must_not_shadow_a_registered_action():
    with pytest.raises(ValueError, match="agent_get"):
        CoreProviderHost(_dispatcher(), publish_action="agent_get")


def test_distribution_manifest_matches_published_schemes():
    path = Path(__file__).resolve().parents[1] / "core-abilities.toml"
    manifest = tomllib.loads(path.read_text(encoding="utf-8"))
    host = CoreProviderHost(_dispatcher(), publish_action="publish_ui")
    assert manifest["schemes"] == {
        row["name"]: {"contract": row["contract"], "actions": row["actions"]}
        for row in host.provider_schemes(SCHEMES)
    }


async def test_attachment_download_uses_message_object_and_original_domain() -> None:
    from ghrah.legacy.errors import CoreError

    download = AsyncMock(side_effect=CoreError("ACCESS_DENIED", "无附件租约"))
    host = CoreProviderHost(_dispatcher(), attachment_download=download)
    arguments = {"token": "lease", "attachment_id": "asset"}
    message = _context(provider_object_id="message", scheme_id="message")
    for context, action in ((_context(), "room_model_attachment"), (message, "message_get")):
        with pytest.raises(ProviderFault) as unsupported:
            await host.download(context, action, arguments)
        assert unsupported.value.code == "NOT_SUPPORTED"
    download.assert_not_called()
    with pytest.raises(ProviderFault) as denied:
        await host.download(message, "room_model_attachment", arguments)
    assert (denied.value.code, denied.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")
    download.assert_awaited_once_with("domain", arguments)
