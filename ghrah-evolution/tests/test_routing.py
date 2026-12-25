# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""TOML 声明、动作枚举与路由表三者必须逐字一致。"""

from __future__ import annotations

import asyncio
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from ghrah_evolution.actions import Action
from ghrah_evolution.facades import HANDLERS
from ghrah_evolution.routing import Dispatcher, build_routes, decode_input

MANIFEST = Path(__file__).resolve().parents[1] / "evolution.toml"


@dataclass
class _Config:
    root: Path = Path("/tmp/evolution")
    default_model: str = "model"
    mode: str = "ingest"


class _Service:
    def __init__(self) -> None:
        self.config = _Config()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list_trajectories(self, **kwargs: Any) -> list[dict[str, Any]]:
        self.calls.append(("list_trajectories", kwargs))
        return [{"trajectory_id": "t1"}]

    def get(self, task_id: str) -> dict[str, Any]:
        self.calls.append(("get", {"task_id": task_id}))
        return {"task_id": task_id}

    def start(self, task_id: str) -> dict[str, Any]:
        self.calls.append(("start", {"task_id": task_id}))
        return {"task_id": task_id, "status": "ingesting"}


def _dispatcher() -> tuple[Dispatcher, _Service]:
    service = _Service()
    return Dispatcher(service, build_routes(HANDLERS)), service


def test_manifest_actions_match_enum() -> None:
    declared = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
    listed = declared["schemes"]["evolution"]["actions"]
    assert sorted(listed) == sorted(action.value for action in Action)


def test_every_action_has_exactly_one_route() -> None:
    routes = build_routes(HANDLERS)
    assert set(routes) == set(Action)
    assert len(HANDLERS) == len(Action)


def test_dispatch_decodes_and_reports_effect() -> None:
    dispatcher, service = _dispatcher()
    value, effect = asyncio.run(
        dispatcher.dispatch("catalog_trajectories", {"limit": 5, "interface_url": "http://o"})
    )
    assert value == [{"trajectory_id": "t1"}]
    assert effect == "NO_EFFECT"
    assert service.calls == [
        ("list_trajectories", {"limit": 5, "offset": 0, "interface_url": "http://o"})
    ]


def test_dispatch_accepts_enum_and_reports_write_effect() -> None:
    dispatcher, service = _dispatcher()
    asyncio.run(dispatcher.dispatch(Action.TASK_START, {"task_id": "abc"}))
    assert dispatcher.route(Action.TASK_START).effect == "EFFECT_OCCURRED"


def test_unknown_argument_is_rejected() -> None:
    with pytest.raises(ValueError, match="未知参数"):
        decode_input(HANDLERS[0].input_type, {"nope": 1})


def test_missing_argument_is_rejected() -> None:
    spec = next(row for row in HANDLERS if row.action is Action.TASK_GET)
    with pytest.raises(ValueError, match="缺少参数: task_id"):
        decode_input(spec.input_type, {})


def test_create_requires_selection_or_paths() -> None:
    dispatcher, _service = _dispatcher()
    with pytest.raises(ValueError, match="需要 session_ids"):
        asyncio.run(dispatcher.dispatch("tasks_create", {}))


def test_unknown_action_is_rejected() -> None:
    dispatcher, _service = _dispatcher()
    with pytest.raises(ValueError, match="未登记的动作"):
        asyncio.run(dispatcher.dispatch("task_events", {}))
