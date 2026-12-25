# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""TOML 声明、动作枚举与路由表三者必须逐字一致。"""

from __future__ import annotations

import asyncio
import tomllib
from pathlib import Path
from typing import Any

import pytest
from ghrah.subject.quality.actions import Action
from ghrah.subject.quality.config import QualityHttpConfig
from ghrah.subject.quality.facades import HANDLERS, QualityRuntime
from ghrah.subject.quality.routing import Dispatcher, build_routes, decode_input

MANIFEST = Path(__file__).resolve().parents[2] / "quality.toml"
ROOT = Path(__file__).resolve().parent / "quality-root"


class _Service:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list(self, **kwargs: Any) -> Any:
        self.calls.append(("list", kwargs))

        class _Page:
            items: list[Any] = []
            next_cursor = None
            has_more = False

        return _Page()


def _dispatcher() -> tuple[Dispatcher, _Service]:
    service = _Service()
    runtime = QualityRuntime(QualityHttpConfig(root=ROOT), service)  # type: ignore[arg-type]
    return Dispatcher(runtime, build_routes(HANDLERS)), service


def test_manifest_actions_match_enum() -> None:
    declared = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
    listed = declared["schemes"]["quality"]["actions"]
    assert sorted(listed) == sorted(action.value for action in Action)


def test_every_action_has_exactly_one_route() -> None:
    routes = build_routes(HANDLERS)
    assert set(routes) == set(Action)
    assert len(HANDLERS) == len(Action)


def test_dispatch_lists_tasks_under_configured_root() -> None:
    dispatcher, service = _dispatcher()
    value, effect = asyncio.run(dispatcher.dispatch("tasks_list", {"limit": 3}))
    assert effect == "NO_EFFECT"
    assert value == {"items": [], "next_cursor": None, "has_more": False}
    assert service.calls == [
        (
            "list",
            {"root": str(ROOT), "limit": 3, "cursor": None, "project_id": None},
        )
    ]


def test_create_requires_package_or_ability() -> None:
    dispatcher, _service = _dispatcher()
    with pytest.raises(ValueError, match="必须提供 package 或 ability"):
        asyncio.run(dispatcher.dispatch("tasks_create", {}))


def test_create_rejects_both_package_and_ability() -> None:
    dispatcher, _service = _dispatcher()
    with pytest.raises(ValueError, match="只能二选一"):
        asyncio.run(dispatcher.dispatch("tasks_create", {"package": "/p", "ability": "ns.name"}))


def test_unknown_argument_is_rejected() -> None:
    with pytest.raises(ValueError, match="未知参数"):
        decode_input(HANDLERS[0].input_type, {"nope": 1})


def test_missing_argument_is_rejected() -> None:
    spec = next(row for row in HANDLERS if row.action is Action.TASK_REPORT)
    with pytest.raises(ValueError, match="缺少参数: check_id"):
        decode_input(spec.input_type, {})


def test_write_actions_declare_effect() -> None:
    effects = {row.action: row.effect for row in HANDLERS}
    assert effects[Action.TASKS_CREATE] == "EFFECT_OCCURRED"
    assert effects[Action.TASK_START] == "EFFECT_OCCURRED"
    assert effects[Action.TASK_CANCEL] == "EFFECT_OCCURRED"
    assert effects[Action.TASK_GET] == "NO_EFFECT"
