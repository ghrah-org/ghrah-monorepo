# SPDX-License-Identifier: Apache-2.0
"""按连接选择桌面协议。两版命令都只写入同一个桌面模型。"""

import json
from dataclasses import asdict, dataclass
from typing import TypeGuard

from .changes import Create, MoveContent, SplitContent
from .state import Action, Command, Desktop, Snapshot
from .tree import Location


@dataclass(frozen=True, slots=True)
class Receipt:
    """请求标识只用于关联当前连接上的一次命令。"""

    request: int | None
    error: str | None


def _counter(value: object) -> TypeGuard[int]:
    return type(value) is int and 0 <= value < 2**53


def _location(data: object) -> Location:
    if not isinstance(data, dict) or data.keys() != {"parent", "slot"}:
        raise ValueError
    parent, slot = data["parent"], data["slot"]
    if not isinstance(parent, str) or not isinstance(slot, str):
        raise ValueError
    return Location(parent, slot)


def _operation(name: str, args: dict[str, object]) -> Action | Create | SplitContent | MoveContent:
    if name == "split" and args.keys() == {"source"}:
        return SplitContent(_location(args["source"]))
    if name == "move" and args.keys() == {"source", "destination", "before"}:
        source, before = args["source"], args["before"]
        if before is not None and not isinstance(before, str):
            raise ValueError
        return MoveContent(
            None if source is None else _location(source),
            _location(args["destination"]),
            before,
        )
    if args:
        raise ValueError
    if name == "newWindow":
        return Create.WINDOW
    if name == "newTab":
        return Create.TAB
    return Action(name)


def _decode(data: dict[str, object], multi: bool) -> Command:
    catalog, revision = data.pop("catalog"), data.pop("revision")
    name, target = data.pop("action"), data.pop("target")
    if not _counter(catalog) or not _counter(revision):
        raise ValueError
    if not isinstance(name, str) or not isinstance(target, str) or (not multi and data):
        raise ValueError
    action = _operation(name, data) if multi else Action(name)
    return Command(catalog, revision, action, target)


def dispatch(desktop: Desktop, message: str, *, multi: bool = False) -> Receipt:
    """拒绝未协商的操作和额外字段。多窗命令必须绑定当前桌面。"""
    try:
        data = json.loads(message)
    except ValueError, RecursionError:
        data = None
    if not isinstance(data, dict) or not _counter(request := data.pop("request", None)):
        return Receipt(None, "INVALID_COMMAND")
    try:
        if multi:
            root = data.pop("desktop")
            if not isinstance(root, str):
                raise ValueError
            if root != desktop.snapshot().topology.root:
                return Receipt(request, "STALE_TARGET")
        command = _decode(data, multi)
    except KeyError, ValueError:
        return Receipt(request, "INVALID_COMMAND")
    return Receipt(request, desktop.execute(command))


def _structure(snapshot: Snapshot) -> dict[str, object]:
    topology = snapshot.topology
    # 所有权由实例与 owner 唯一表达。未挂载的内容仍在实体表中。
    return {
        "schema": 2,
        "desktop": topology.root,
        "apps": [asdict(app) for app in topology.instances],
        "surfaces": [asdict(item) for item in topology.surfaces],
        "slots": [
            {**asdict(location), "children": list(children)}
            for location, children in topology.attachment.slots.items()
        ],
    }


def encode(
    snapshot: Snapshot, receipt: Receipt | None = None, *, multi: bool = False
) -> dict[str, object]:
    """用同一修订的目录和实例编码通知或命令结果。"""
    result: dict[str, object] = {
        "catalog": snapshot.catalog.revision,
        "directory": snapshot.catalog.directory(desktop=True),
        "revision": snapshot.revision,
    }
    if multi:
        result.update(_structure(snapshot))
    else:
        result.update(schema=1, apps=[asdict(app) for app in snapshot.apps])
    if receipt is not None:
        result["receipt"] = asdict(receipt)
    return result
