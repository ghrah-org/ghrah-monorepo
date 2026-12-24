# SPDX-FileCopyrightText: 2026 ghrah contributors
#
# SPDX-License-Identifier: Apache-2.0

"""模块发布登记描述时附带自己的能力坞贡献。"""

import asyncio

from ghrah_observer_backend.publication import publish_ui


class _Caller:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.closed: list[str] = []

    async def open_receipt(self, path: str, *, actions: list[str]) -> dict:
        self.calls.append(("open", path, {"actions": actions}))
        return {"handle_id": "publication-handle", "domain_id": "observer-domain"}

    async def call(self, handle: str, action: str, arguments: dict) -> dict:
        self.calls.append((action, handle, arguments))
        return {"changed": True}

    async def close(self, handle: str) -> None:
        self.closed.append(handle)


def _configuration() -> dict:
    return {
        "observer_publication": {
            "path": "/observer",
            "descriptor": {
                "component": "quality",
                "node": "quality.workspace",
                "module": "quality.js",
                "routes": [],
                "slots": [],
                "target": "/quality",
            },
        }
    }


def test_publish_ui_attaches_owned_contributions_without_mutating_input() -> None:
    """贡献随登记提交，并保持发行版生成的原始描述不变。"""
    caller = _Caller()
    configuration = _configuration()
    contribution = {
        "point": "instance.dock",
        "id": "quality",
        "label": "质检",
        "order": 20,
        "icon": "QualityIcon",
        "view": "QualityView",
    }
    result = asyncio.run(
        publish_ui(
            caller,
            configuration,
            {"observer_domain": "observer-domain", "generation": 7},
            contributions=[contribution],
        )
    )
    assert result.value == {"changed": True}
    assert result.reported_effect == "EFFECT_OCCURRED"
    assert caller.closed == ["publication-handle"]
    action, _, arguments = caller.calls[1]
    assert action == "register"
    assert arguments["generation"] == 7
    assert arguments["contributions"] == [contribution]
    assert "contributions" not in configuration["observer_publication"]["descriptor"]


def test_publish_ui_without_contributions_keeps_legacy_descriptor() -> None:
    """未声明贡献的发布者保持原有登记载荷。"""
    caller = _Caller()
    result = asyncio.run(
        publish_ui(
            caller,
            _configuration(),
            {"observer_domain": "observer-domain", "generation": 3},
        )
    )
    assert result.reported_effect == "EFFECT_OCCURRED"
    assert "contributions" not in caller.calls[1][2]
