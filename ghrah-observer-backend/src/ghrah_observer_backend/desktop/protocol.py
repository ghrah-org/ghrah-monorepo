# SPDX-License-Identifier: Apache-2.0
"""桌面协议只接收用户意图。结构、会话状态与回执在同一快照中发布。"""

import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from types import MappingProxyType
from typing import TypeGuard

from .changes import Create, Lend, MoveContent, Return, SplitContent
from .native import NativeSession
from .state import Action, Command, Desktop, Snapshot
from .tree import Location


@dataclass(frozen=True, slots=True)
class Receipt:
    """请求标识只用于关联当前连接上的一次命令。"""

    request: int
    error: str | None


class MissingRequestError(ValueError):
    """无法关联本连接上的请求，宿主必须终止协议会话。"""


def _counter(value: object) -> TypeGuard[int]:
    return type(value) is int and 0 <= value < 2**53


def _location(data: object) -> Location:
    if not isinstance(data, dict) or data.keys() != {"parent", "slot"}:
        raise ValueError
    parent, slot = data["parent"], data["slot"]
    if not isinstance(parent, str) or not isinstance(slot, str):
        raise ValueError
    return Location(parent, slot)


type Decoder = Callable[
    [dict[str, object]], Action | Create | SplitContent | MoveContent | Lend | Return
]


def _simple(action: Action | Create) -> Decoder:
    def decode(args: dict[str, object]) -> Action | Create:
        if args:
            raise ValueError
        return action

    return decode


def _split(args: dict[str, object]) -> SplitContent:
    if args.keys() != {"source"}:
        raise ValueError
    return SplitContent(_location(args["source"]))


def _move(args: dict[str, object]) -> MoveContent:
    if args.keys() != {"source", "destination", "before"}:
        raise ValueError
    source, before = args["source"], args["before"]
    if before is not None and not isinstance(before, str):
        raise ValueError
    return MoveContent(
        None if source is None else _location(source),
        _location(args["destination"]),
        before,
    )


def _lend(args: dict[str, object]) -> Lend:
    if (
        args.keys() != {"source", "destination", "expectedOccupant"}
        or args["expectedOccupant"] is not None
    ):
        raise ValueError
    return Lend(_location(args["source"]), _location(args["destination"]))


def _return(args: dict[str, object]) -> Return:
    if args.keys() != {"binding"} or not isinstance(args["binding"], str):
        raise ValueError
    return Return(args["binding"])


# 只有显式列出的浏览器命令可达，受信适配器事实不经此入口。
DECODERS: Mapping[str, Decoder] = MappingProxyType(
    {
        "launch": _simple(Action.LAUNCH),
        "show": _simple(Action.SHOW),
        "close": _simple(Action.CLOSE),
        "exit": _simple(Action.EXIT),
        "newWindow": _simple(Create.WINDOW),
        "newTab": _simple(Create.TAB),
        "split": _split,
        "move": _move,
        "lend": _lend,
        "return": _return,
    }
)


def _decode(data: dict[str, object]) -> Command:
    catalog, revision = data.pop("catalog"), data.pop("revision")
    name, target = data.pop("action"), data.pop("target")
    if not _counter(catalog) or not _counter(revision):
        raise ValueError
    if not isinstance(name, str) or not isinstance(target, str):
        raise ValueError
    return Command(catalog, revision, DECODERS[name](data), target)


def dispatch(desktop: Desktop, message: str) -> Receipt:
    """所有命令必须绑定当前桌面，并严格匹配所需参数。"""
    try:
        data = json.loads(message)
    except ValueError, RecursionError:
        data = None
    if not isinstance(data, dict) or not _counter(request := data.pop("request", None)):
        raise MissingRequestError
    try:
        root = data.pop("desktop")
        if not isinstance(root, str):
            raise ValueError
        if root != desktop.snapshot().topology.root:
            return Receipt(request, "STALE_TARGET")
        command = _decode(data)
    except KeyError, ValueError:
        return Receipt(request, "INVALID_COMMAND")
    return Receipt(request, desktop.execute(command))


def structure(snapshot: Snapshot) -> dict[str, object]:
    """投影纯结构，版本、入口类型及可用操作由协议层单独约束。"""
    topology = snapshot.topology
    # 所有权由实例与 owner 唯一表达。未挂载的内容仍在实体表中。
    return {
        "desktop": topology.root,
        "apps": [asdict(app) for app in topology.instances],
        "surfaces": [asdict(item) for item in topology.surfaces],
        "slots": [
            {**asdict(location), "children": list(children)}
            for location, children in topology.attachment.slots.items()
        ],
    }


def _session(session: NativeSession, streams: dict[str, str]) -> dict[str, object]:
    # 适配器的请求号、原生键和事件流水保留在后端。
    requests = {r.target: r.state.name.lower() for r in session.requests}
    return {
        "instance": session.instance,
        "phase": "syncing" if session.waiting_for is not None else session.phase.name.lower(),
        "exit": requests.get(session.instance),
        "windows": [
            {
                "surface": w.surface,
                **({"stream": streams[w.surface]} if w.surface in streams else {}),
                "mapping": w.number,
                "title": w.title,
                "close": requests.get(w.surface),
            }
            for w in session.windows
        ],
    }


def encode(
    snapshot: Snapshot,
    receipt: Receipt | None = None,
    *,
    launch_failed: str | None = None,
    streams: dict[str, str] | None = None,
) -> dict[str, object]:
    """从同一快照编码桌面结构、接纳与原生窗口状态。"""
    result: dict[str, object] = {
        "schema": 1,
        "catalog": snapshot.catalog.revision,
        "directory": snapshot.catalog.desktop_directory(),
        "revision": snapshot.revision,
        **structure(snapshot),
        "applications": [
            {
                "entry": a.entry,
                "title": a.title,
                **({"titleEn": a.title_en} if a.title_en else {}),
                "tabs": "tabs" in a.capabilities,
                "files": "textFiles" in a.capabilities,
            }
            for a in snapshot.applications
        ],
        "lenders": sorted(snapshot.lenders),
        "loans": [asdict(loan) for loan in snapshot.topology.loans],
        "native": sorted(snapshot.native_entries),
        "sessions": [_session(session, streams or {}) for session in snapshot.sessions],
    }
    if snapshot.catalog.programs:
        result["programs"] = [asdict(p) for p in snapshot.catalog.programs]
    if snapshot.hosts:
        result["hosts"] = sorted(snapshot.hosts)
    if launch_failed is not None:
        result["launchFailed"] = launch_failed
    if receipt is not None:
        result["receipt"] = asdict(receipt)
    return result
