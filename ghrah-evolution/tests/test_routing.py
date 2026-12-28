# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 路由契约：声明、显式路由、严格编解码与真实 effect。"""

from __future__ import annotations

import asyncio
import tomllib
from pathlib import Path

import pytest
from ghrah_evolution.bootstrap import build_runtime
from ghrah_evolution.entity.inputs import (
    CatalogTrajectoriesInput,
    ConfigGetInput,
    TaskAdoptInput,
    TaskCancelInput,
    TaskGetInput,
    TaskRetryInput,
    TaskRollbackInput,
    TasksCreateInput,
    TasksListInput,
    TaskStartInput,
    TaskViewGetInput,
)
from ghrah_evolution.entity.results import (
    ConfigVO,
    TaskAdoptVO,
    TaskCancelVO,
    TaskDetailVO,
    TaskJobVO,
    TaskRollbackVO,
    TaskViewGetVO,
)
from ghrah_evolution.routing import (
    EFFECT_OCCURRED,
    NO_EFFECT,
    VO_TYPES,
    Action,
    ActionOutcome,
    CallContext,
    EvolutionContractError,
    InvalidActionError,
    RouteNotRegisteredError,
    RouteSpec,
    build_routes,
    decode_input,
    encode_outcome,
    encode_vo,
    validate_contract,
)
from ghrah_evolution.service.config import EvolutionConfig

MANIFEST = Path(__file__).resolve().parents[1] / "evolution.toml"
CONTEXT = CallContext(channel="test")

INPUT_TYPES: dict[Action, type[object]] = {
    Action.CONFIG_GET: ConfigGetInput,
    Action.CATALOG_TRAJECTORIES: CatalogTrajectoriesInput,
    Action.TASKS_LIST: TasksListInput,
    Action.TASKS_CREATE: TasksCreateInput,
    Action.TASK_GET: TaskGetInput,
    Action.TASK_VIEW_GET: TaskViewGetInput,
    Action.TASK_START: TaskStartInput,
    Action.TASK_RETRY: TaskRetryInput,
    Action.TASK_ADOPT: TaskAdoptInput,
    Action.TASK_ROLLBACK: TaskRollbackInput,
    Action.TASK_CANCEL: TaskCancelInput,
}


def _handler(context: CallContext, payload: object) -> ActionOutcome:
    del context, payload
    return ActionOutcome(ConfigVO(root="r", default_model="m", mode="ingest"))


def _routes(*, skip: Action | None = None) -> dict[Action, RouteSpec]:
    rows = {
        action: RouteSpec(action, input_type, _handler)
        for action, input_type in INPUT_TYPES.items()
        if action is not skip
    }
    return rows


def _runtime(tmp_path: Path):
    return build_runtime(EvolutionConfig(root=tmp_path))


def test_manifest_actions_match_enum_in_declared_order() -> None:
    declared = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
    evolution = declared["schemes"]["evolution"]
    assert evolution["contract"] == "ghrah.evolution/v1"
    assert evolution["actions"] == [action.value for action in Action]
    assert declared["schemes"]["lifecycle"]["actions"] == ["publish_ui"]


def test_runtime_freezes_one_route_per_action(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    assert runtime.dispatcher.actions == tuple(action.value for action in Action)
    validate_contract(build_routes(_routes().values()))
    assert set(VO_TYPES) == set(Action)


def test_contract_rejects_missing_route() -> None:
    routes = build_routes(_routes(skip=Action.TASK_CANCEL).values())
    with pytest.raises(EvolutionContractError, match="缺少路由行: task_cancel"):
        validate_contract(routes)


def test_contract_rejects_scheme_action_order_drift() -> None:
    drifted = ({"name": "evolution", "contract": "ghrah.evolution/v1", "actions": ["config_get"]},)
    with pytest.raises(EvolutionContractError, match="动作顺序"):
        validate_contract(build_routes(_routes().values()), schemes=drifted)


def test_contract_rejects_missing_vo_registration() -> None:
    incomplete = {action: vo for action, vo in VO_TYPES.items() if action is not Action.TASK_CANCEL}
    with pytest.raises(EvolutionContractError, match="缺少 VO 注册: task_cancel"):
        validate_contract(build_routes(_routes().values()), vo_types=incomplete)


def test_contract_rejects_duplicate_action_routes() -> None:
    rows = list(_routes().values())
    rows.append(RouteSpec(Action.CONFIG_GET, ConfigGetInput, _handler))
    with pytest.raises(ValueError, match="重复注册"):
        build_routes(rows)


def test_dispatch_returns_typed_vo_and_no_effect(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    outcome = asyncio.run(runtime.dispatcher.dispatch("config_get", CONTEXT, {}))
    assert isinstance(outcome.value, ConfigVO)
    assert outcome.effect == NO_EFFECT
    wire, effect = encode_outcome(Action.CONFIG_GET, outcome)
    assert wire == {
        "root": str(tmp_path),
        "default_model": runtime.config.default_model,
        "mode": "ingest",
    }
    assert effect == "NO_EFFECT"


def test_dispatch_rejects_unknown_and_missing_arguments(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="未知参数: nope"):
        decode_input(CatalogTrajectoriesInput, {"nope": 1})
    with pytest.raises(ValueError, match="缺少参数: task_id"):
        decode_input(TaskGetInput, {})
    with pytest.raises(ValueError, match="动作参数必须是对象"):
        decode_input(TaskGetInput, ["task_id"])
    with pytest.raises(ValueError, match="缺少参数: task_id"):
        asyncio.run(_runtime(tmp_path).dispatcher.dispatch("task_get", CONTEXT, {}))


def test_decode_input_is_strict_about_types() -> None:
    with pytest.raises(ValueError, match="参数 limit 类型应为 int"):
        decode_input(CatalogTrajectoriesInput, {"limit": True})
    with pytest.raises(ValueError, match="参数 offset 类型应为 int"):
        decode_input(CatalogTrajectoriesInput, {"offset": "3"})
    with pytest.raises(ValueError, match="参数 session_ids 必须是数组"):
        decode_input(TasksCreateInput, {"session_ids": "s1"})
    with pytest.raises(ValueError, match="参数 project_id 类型应为 str"):
        decode_input(
            TasksCreateInput,
            {"selections": [{"project_id": 1, "session_id": "s1"}]},
        )
    with pytest.raises(ValueError, match="缺少参数: version"):
        decode_input(
            TasksCreateInput,
            {"ability": {"full_name": "demo.ability"}},
        )


def test_dispatch_accepts_enum_and_wraps_sync_handler(tmp_path: Path) -> None:
    def handler(context: CallContext, payload: TaskStartInput) -> ActionOutcome:
        del context
        return ActionOutcome(TaskJobVO(task_id=payload.task_id, job="queued"), EFFECT_OCCURRED)

    routes = build_routes([RouteSpec(Action.TASK_START, TaskStartInput, handler)])
    from ghrah_evolution.routing import Dispatcher

    outcome = asyncio.run(
        Dispatcher(routes).dispatch(Action.TASK_START, CONTEXT, {"task_id": "abc"})
    )
    assert outcome.effect == "EFFECT_OCCURRED"
    assert outcome.value == TaskJobVO(task_id="abc", job="queued")


def test_create_requires_selection_or_paths(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    with pytest.raises(ValueError, match="需要 session_ids"):
        asyncio.run(runtime.dispatcher.dispatch("tasks_create", CONTEXT, {}))


def test_unknown_action_is_rejected(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    with pytest.raises(InvalidActionError, match="未登记的动作"):
        asyncio.run(runtime.dispatcher.dispatch("task_events", CONTEXT, {}))
    partial = _routes()
    partial.pop(Action.TASK_CANCEL)
    from ghrah_evolution.routing import Dispatcher

    with pytest.raises(RouteNotRegisteredError, match="未登记的动作"):
        Dispatcher(build_routes(partial.values())).route(Action.TASK_CANCEL)


def test_encode_vo_emits_plain_wire_and_rejects_dict_vo() -> None:
    value = encode_vo(Action.TASK_START, TaskJobVO(task_id="t1", job="queued"))
    assert value == {"task_id": "t1", "job": "queued"}
    with pytest.raises(EvolutionContractError, match="返回值类型不是约定的 VO"):
        encode_vo(Action.TASK_START, {"task_id": "t1"})
    with pytest.raises(EvolutionContractError):
        encode_vo(Action.CONFIG_GET, TaskJobVO(task_id="t1", job="queued"))


def test_unused_vo_imports_keep_contract_types_available() -> None:
    """任务写动作共用 TaskDetailVO/TaskJobVO 等契约 VO，此处锁定其可导出。"""
    assert TaskDetailVO is not None
    assert TaskAdoptVO is not None
    assert TaskRollbackVO is not None
    assert TaskCancelVO is not None
    assert TaskViewGetVO is not None
