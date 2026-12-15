# SPDX-License-Identifier: Apache-2.0
"""应用与窗口的唯一写者。目录由登记方发布，空间和焦点留给宿主。"""

from dataclasses import dataclass, replace
from enum import StrEnum
from uuid import uuid4

from ..catalog import Catalog

PREFERENCES = "@preferences"


class Action(StrEnum):
    """按入口启动、按实例显示或退出、按窗口关闭。"""

    LAUNCH = "launch"
    SHOW = "show"
    EXIT = "exit"
    CLOSE = "close"


class Rejection(StrEnum):
    """拒绝命令时不改变桌面。"""

    STALE_REVISION = "STALE_REVISION"
    STALE_TARGET = "STALE_TARGET"
    ALREADY_VISIBLE = "ALREADY_VISIBLE"


@dataclass(frozen=True, slots=True)
class Command:
    """命令只能作用于发起时看到的目录和桌面修订。"""

    catalog: int
    revision: int
    action: Action
    target: str


@dataclass(frozen=True, slots=True)
class Application:
    """本桌面上的一个实例，窗口关闭后仍可保管视图。"""

    entry: str
    id: str
    window: str | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    """只读视图保留构造时的目录和应用事实。"""

    catalog: Catalog
    revision: int
    apps: tuple[Application, ...]


class Desktop:
    """每个入口最多一个实例。只有目录变化和用户命令能推进状态。"""

    def __init__(self, catalog: Catalog) -> None:
        self._catalog = catalog
        self._revision = 0
        self._apps: dict[str, Application] = {}

    def snapshot(self) -> Snapshot:
        """读取已提交的结构，不执行回收或任何命令。"""
        return Snapshot(self._catalog, self._revision, tuple(self._apps.values()))

    def _available(self, entry: str) -> bool:
        return entry == PREFERENCES or any(
            node.publication == entry and node.parent is None for node in self._catalog.nodes
        )

    def reconcile(self, catalog: Catalog) -> None:
        """接收更新的完整目录，同步撤回已失效的应用实例。"""
        if catalog.revision <= self._catalog.revision:
            return
        self._catalog = catalog
        removed = [key for key in self._apps if not self._available(key)]
        if removed:
            for entry in removed:
                del self._apps[entry]
            self._revision += 1

    def execute(self, command: Command) -> Rejection | None:
        """核对两项修订与精确目标，成功时一次提交一个结构变化。"""
        if command.catalog != self._catalog.revision or command.revision != self._revision:
            return Rejection.STALE_REVISION
        if command.action == Action.LAUNCH:
            target = command.target
            if target in self._apps or not self._available(target):
                return Rejection.STALE_TARGET
            self._apps[target] = Application(target, uuid4().hex, uuid4().hex)
        elif error := self._change(command.action, command.target):
            return error
        self._revision += 1
        return None

    def _change(self, action: Action, target: str) -> Rejection | None:
        for app in self._apps.values():
            if (app.window if action == Action.CLOSE else app.id) == target:
                break
        else:
            return Rejection.STALE_TARGET
        if action == Action.EXIT:
            del self._apps[app.entry]
        elif action == Action.CLOSE:
            self._apps[app.entry] = replace(app, window=None)
        elif app.window is None:
            self._apps[app.entry] = replace(app, window=uuid4().hex)
        else:
            return Rejection.ALREADY_VISIBLE
        return None
