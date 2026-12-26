# SPDX-License-Identifier: Apache-2.0
"""从安装后的应用入口核对服务声明、可选发布客户端与受管登记。"""

import asyncio
import sys
import tomllib
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from ghrah_agentconf_client import __main__ as app
from ghrah_kernel.provider import ProviderFault

ROOT = Path(__file__).resolve().parents[1]


def test_service_and_resource_contracts():
    service = tomllib.loads((ROOT / "services/agentconf-client.toml").read_text())
    assert service["entry"]["loader"]["options"]["module"] == "ghrah_agentconf_client"
    assert service["schemes"]["agentconf"]["actions"] == list(app.ACTIONS)
    assert service["schemes"]["lifecycle"]["actions"] == ["publish_ui"]
    view = service["observer"]["web"]
    assert view["node"] == "agentconf.connections"
    assert view["resource"] == app.BROWSER
    assert view["routes"] == {
        a.replace("_", "-"): {
            "action": a,
            "method": "POST",
            "path": "/api/agentconf/" + a.replace("_", "-"),
        }
        for a in app.BROWSER_ACTIONS
    }
    recipe = tomllib.loads((ROOT / "web/ghrah/recipe.toml").read_text())
    settings = recipe["packages"]["agentconf-settings-web"]
    assert "requires" not in settings
    assert settings["files"] == [
        dict(
            path="web/agentconf/", export="agentconf", format="web-assets", members=[view["module"]]
        )
    ]


@pytest.fixture
def worker(monkeypatch, tmp_path):
    config = dict(
        service_id="agentconf-client",
        administrator="manager",
        identities={},
        agentconf_db_path=str(tmp_path / "empty.db"),
    )
    caller = AsyncMock()
    caller.open_receipt.return_value = {"domain_id": "obs", "handle_id": "handle"}
    caller.call.return_value = {"registered": True, "changed": False}

    @asynccontextmanager
    async def connect():
        yield SimpleNamespace(configuration=config, caller=caller, endpoint=None, enrollment=None)

    monkeypatch.setattr(app, "connect_worker", connect)
    monkeypatch.setattr(app, "StaticIdentityConfig", Mock())
    provider = Mock()
    provider.return_value.serve = AsyncMock()
    monkeypatch.setattr(app, "Provider", provider)
    return config, caller, provider


def test_no_ui_does_not_need_observer(worker, monkeypatch):
    config, caller, provider = worker
    monkeypatch.setitem(sys.modules, "ghrah_observer_client", None)
    asyncio.run(app.run())
    handler = provider.call_args.kwargs["invoke_handler"]
    result = asyncio.run(handler(SimpleNamespace(principal="manager"), "publish", {}))
    assert result.value == {"published": False}
    caller.open_receipt.assert_not_called()
    assert not Path(config["agentconf_db_path"]).exists()
    config["observer_publication"] = {"target": "observer"}
    provider.reset_mock()
    with pytest.raises(ModuleNotFoundError, match="ghrah_observer_client"):
        asyncio.run(app.run())
    provider.assert_not_called()


@pytest.mark.parametrize("failure", [None, "identity", "domain", "receipt"])
def test_registration(worker, failure):
    config, caller, provider = worker
    descriptor = {"node": "agentconf.connections"}
    config["observer_publication"] = {"path": "/register", "descriptor": descriptor}
    asyncio.run(app.run())
    handler = provider.call_args.kwargs["invoke_handler"]
    context = SimpleNamespace(principal="other" if failure == "identity" else "manager")
    if failure == "receipt":
        caller.call.return_value = {"changed": False}
    args = {"observer_domain": "old" if failure == "domain" else "obs", "generation": 3}
    invocation = handler(context, "publish_ui", args)
    if failure:
        with pytest.raises(ProviderFault) as err:
            asyncio.run(invocation)
        assert (
            err.value.code
            == {
                "identity": "ACCESS_DENIED",
                "domain": "PROVIDER_UNAVAILABLE",
                "receipt": "PROTOCOL_ERROR",
            }[failure]
        )
    else:
        assert asyncio.run(invocation).reported_effect == "NO_EFFECT"
    if failure == "identity":
        caller.open_receipt.assert_not_called()
    else:
        caller.close.assert_awaited_once_with("handle")
    if failure in ("identity", "domain"):
        caller.call.assert_not_called()
    else:
        caller.call.assert_awaited_once_with("handle", "register", {**descriptor, "generation": 3})
