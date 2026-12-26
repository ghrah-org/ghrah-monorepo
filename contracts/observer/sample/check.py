# SPDX-License-Identifier: Apache-2.0
"""只安装 SDK 与发布客户端后即可用标准库核对登记行为。"""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

from ghrah_kernel.provider import ProviderFault, ProviderResult
from ghrah_observer_backend.publication import publish_ui as legacy
from ghrah_observer_client import REGISTRY_CONTRACT, publish_ui


async def main() -> None:
    """重放最小应用、旧入口、重复登记与失败回执。"""
    sample = json.loads(Path(__file__).with_name("publication.json").read_bytes())
    assert sample["registry"] == REGISTRY_CONTRACT
    assert legacy is publish_ui
    config, args = sample["configuration"], sample["arguments"]
    publication = config["observer_publication"]
    caller = AsyncMock()
    caller.open_receipt.return_value = {"domain_id": args["observer_domain"], "handle_id": "h"}
    for publish, changed, effect in [
        (publish_ui, True, "EFFECT_OCCURRED"),
        (legacy, False, "NO_EFFECT"),
    ]:
        reply = {"registered": True, "changed": changed}
        caller.call.return_value = reply
        assert await publish(caller, config, args) == ProviderResult(reply, effect)
        caller.open_receipt.assert_awaited_once_with(publication["path"], actions=["register"])
        caller.call.assert_awaited_once_with(
            "h", "register", publication["descriptor"] | {"generation": args["generation"]}
        )
        caller.close.assert_awaited_once_with("h")
        caller.reset_mock()

    for selected, arguments, code, effect, opened, called in [
        ({}, args, "ACCESS_DENIED", "NO_EFFECT", 0, 0),
        (config, args | {"generation": True}, "INVALID_ARGUMENT", "NO_EFFECT", 0, 0),
        (config, args | {"observer_domain": "other"}, "PROVIDER_UNAVAILABLE", "NO_EFFECT", 1, 0),
        (config, args, "PROTOCOL_ERROR", "UNKNOWN", 1, 1),
    ]:
        caller.call.return_value = {"registered": True}
        try:
            await publish_ui(caller, selected, arguments)
        except ProviderFault as exc:
            assert (exc.code, exc.effect) == (code, effect)
        else:
            raise AssertionError(code)
        assert caller.open_receipt.await_count == caller.close.await_count == opened
        assert caller.call.await_count == called
        caller.reset_mock()


if __name__ == "__main__":
    asyncio.run(main())
