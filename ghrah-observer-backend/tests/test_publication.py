# SPDX-License-Identifier: Apache-2.0
"""通过发布方的调用形状验证登记、撤回与失败证据。"""

import json
import tomllib
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from ghrah_kernel.provider import ProviderFault, ProviderResult
from ghrah_observer_backend.publication import REGISTRY_CONTRACT, publish_ui
from registry_fixture import Registry, publisher

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = json.loads((ROOT / "contracts/observer/sample/publication.json").read_bytes())
CONFIG = SAMPLE["configuration"]
ARGS = SAMPLE["arguments"]
RECEIPT = {"domain_id": ARGS["observer_domain"], "handle_id": "h"}


async def test_minimal_publication(tmp_path):
    component = tomllib.loads((ROOT / "ghrah-observer-backend/component.toml").read_text())
    contract = component["providers"]["observer"]["schemes"]["observer"]["contract"]
    assert contract == SAMPLE["registry"] == REGISTRY_CONTRACT
    descriptor = CONFIG["observer_publication"]["descriptor"]
    name = descriptor["component"]
    (tmp_path / descriptor["module"]).touch()
    registry = Registry(None, {name: tmp_path}, descriptions={name: descriptor})
    assert registry.visible(name) is None
    await registry.admit_managed(name, "source", ARGS["generation"])

    async def register(handle, action, data):
        assert handle == "h"
        return (await registry.host.invoke(publisher(name, "source"), action, data)).value

    caller = AsyncMock()
    caller.open_receipt.return_value = RECEIPT
    caller.call.side_effect = register
    for changed, effect in [(True, "EFFECT_OCCURRED"), (False, "NO_EFFECT")]:
        assert await publish_ui(caller, CONFIG, ARGS) == ProviderResult(
            {"registered": True, "changed": changed}, effect
        )
    assert registry.visible(name) is not None
    await registry.withdraw_managed(name, "source", ARGS["generation"])
    with pytest.raises(ProviderFault) as exc:
        await publish_ui(caller, CONFIG, ARGS)
    assert (exc.value.code, exc.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")
    assert registry.visible(name) is None
    assert caller.close.await_count == 3


@pytest.mark.parametrize(
    "config,args,code",
    [
        ({}, ARGS, "ACCESS_DENIED"),
        ({"observer_publication": {}}, ARGS, "INVALID_ARGUMENT"),
        (CONFIG, ARGS | {"observer_domain": ""}, "INVALID_ARGUMENT"),
        (CONFIG, ARGS | {"generation": True}, "INVALID_ARGUMENT"),
        (CONFIG, ARGS | {"generation": 0}, "INVALID_ARGUMENT"),
    ],
)
async def test_bad_input_never_opens(config, args, code):
    caller = AsyncMock()
    with pytest.raises(ProviderFault) as exc:
        await publish_ui(caller, config, args)
    assert (exc.value.code, exc.value.effect) == (code, "NO_EFFECT")
    caller.open_receipt.assert_not_awaited()


@pytest.mark.parametrize(
    "reply",
    [
        None,
        {"registered": True},
        {"registered": False, "changed": False},
        {"registered": True, "changed": 1},
        {"registered": True, "changed": "false"},
    ],
)
async def test_invalid_reply_never_claims_success_or_safe_retry(reply):
    caller = AsyncMock()
    caller.open_receipt.return_value = RECEIPT
    caller.call.return_value = reply
    with pytest.raises(ProviderFault) as exc:
        await publish_ui(caller, CONFIG, ARGS)
    assert (exc.value.code, exc.value.effect) == ("PROTOCOL_ERROR", "UNKNOWN")
    caller.close.assert_awaited_once_with("h")
    caller.call.assert_awaited_once()


async def test_preserve_transport_error_on_close_failure():
    caller = AsyncMock()
    caller.open_receipt.return_value = RECEIPT
    failure = TimeoutError()
    caller.call.side_effect = failure
    caller.close.side_effect = OSError()
    with pytest.raises(TimeoutError) as exc:
        await publish_ui(caller, CONFIG, ARGS)
    assert exc.value is failure
    caller.close.assert_awaited_once_with("h")
