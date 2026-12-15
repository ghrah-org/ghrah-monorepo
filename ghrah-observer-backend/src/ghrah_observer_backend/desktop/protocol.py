# SPDX-License-Identifier: Apache-2.0
"""桌面 v1 的封闭命令与回执编码，不访问网络或活动发布表。"""

import json
from dataclasses import asdict, dataclass
from typing import TypeGuard

from .state import Action, Command, Desktop, Snapshot


@dataclass(frozen=True, slots=True)
class Receipt:
    """请求标识只用于关联当前连接上的一次命令。"""

    request: int | None
    error: str | None


def _counter(value: object) -> TypeGuard[int]:
    return type(value) is int and 0 <= value < 2**53


def _decode(data: dict[str, object]) -> Command | None:
    if data.keys() != {"request", "catalog", "revision", "action", "target"}:
        return None
    catalog, revision = data["catalog"], data["revision"]
    target = data["target"]
    if not _counter(catalog) or not _counter(revision) or not isinstance(target, str):
        return None
    try:
        action = Action(data["action"])
    except ValueError:
        return None
    return Command(catalog, revision, action, target)


def dispatch(desktop: Desktop, message: str) -> Receipt:
    """只将格式正确的命令交给桌面，拒绝缺失字段、额外字段和非法修订。"""
    try:
        data = json.loads(message)
    except ValueError, RecursionError:
        data = None
    if not isinstance(data, dict) or not _counter(request := data.get("request")):
        return Receipt(None, "INVALID_COMMAND")
    command = _decode(data)
    if command is None:
        return Receipt(request, "INVALID_COMMAND")
    return Receipt(request, desktop.execute(command))


def encode(snapshot: Snapshot, receipt: Receipt | None = None) -> dict[str, object]:
    """用同一修订的目录和实例编码通知或命令结果。"""
    result: dict[str, object] = {
        "schema": 1,
        "catalog": snapshot.catalog.revision,
        "directory": snapshot.catalog.directory(desktop=True),
        "revision": snapshot.revision,
        "apps": [asdict(app) for app in snapshot.apps],
    }
    if receipt is not None:
        result["receipt"] = asdict(receipt)
    return result
