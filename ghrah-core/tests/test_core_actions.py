"""核验 Core 动作清单、TOML 声明与显式路由表保持一致。"""

import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ghrah_core.ability_management.ability_api import ACTIONS as API_ACTIONS
from ghrah_core.project_runtime.core_actions import CoreActions
from ghrah_core.project_runtime.core_management import SCHEMES
from ghrah_core.project_runtime.model_contract import INPUT_ACTION
from ghrah_kernel.provider import ProviderFault, ProviderResult


class _Abilities:
    """只提供路由构造所需界面的能力服务替身。"""

    api = SimpleNamespace(handlers=lambda: {name: (lambda: None) for name in API_ACTIONS})

    async def import_action(self, owner: str | None, action: str, args: dict) -> ProviderResult:
        """占位的能力导入入口。"""
        raise NotImplementedError

    async def publish(self, caller: object, args: dict) -> ProviderResult:
        """占位的能力发布入口。"""
        raise NotImplementedError


def _routes(publish_action: str = "publish") -> dict[str, object]:
    """构造完整路由表而不启动任何服务。"""
    return CoreActions(
        caller=object(),
        abilities=_Abilities(),
        messages=object(),
        room_messages=object(),
        assets=object(),
        agents=object(),
        agent_provider=object(),
        admissions=SimpleNamespace(admit=AsyncMock(), withdraw=AsyncMock()),
        registry=object(),
        identities=object(),
        config={"administrator": "admin"},
        service="core",
        publish_action=publish_action,
        subject_principal="subject",
        writes={},
    ).routes


def test_core_routes_cover_every_published_action() -> None:
    expected = {action for spec in SCHEMES for action in spec["actions"]}
    assert set(_routes()) | {INPUT_ACTION} == expected
    assert (set(_routes("publish_ui")) | {INPUT_ACTION}) == (expected - {"publish"}) | {
        "publish_ui"
    }


def test_core_toml_declares_the_same_actions_as_runtime_schemes() -> None:
    path = Path(__file__).resolve().parents[1] / "core-management.toml"
    with path.open("rb") as handle:
        manifest = tomllib.load(handle)
    declared = manifest["providers"]["core-abilities"]["schemes"]
    published = {spec["name"]: spec["actions"] for spec in SCHEMES}
    assert {name: scheme["actions"] for name, scheme in declared.items()} == published


@pytest.mark.asyncio
async def test_unknown_core_action_is_rejected() -> None:
    from ghrah_kernel.context import ProviderContext

    actions = CoreActions(
        caller=object(),
        abilities=_Abilities(),
        messages=object(),
        room_messages=object(),
        assets=object(),
        agents=object(),
        agent_provider=object(),
        admissions=SimpleNamespace(admit=AsyncMock(), withdraw=AsyncMock()),
        registry=object(),
        identities=object(),
        config={"administrator": "admin"},
        service="core",
        publish_action="publish",
        subject_principal="subject",
        writes={},
    )
    context = ProviderContext(
        principal="admin",
        session_id="session",
        caller_domain_id="domain",
        resolution_scope=None,
        scheme_id="core",
        provider_object_id="agent",
    )
    with pytest.raises(ProviderFault, match="不支持的 Core 动作"):
        await actions.invoke(context, "not_an_action", {})
