# SPDX-License-Identifier: Apache-2.0
"""单条桌面命令的局部候选。复制索引和槽序列，沿用仍存活的实体。"""

from dataclasses import dataclass
from enum import Enum, auto
from uuid import uuid4

from .topology import ApplicationInstance, DesktopSurface, Role, Topology
from .tree import Location


class Create(Enum):
    """后端内部操作，分别以应用实例和普通窗口为目标。"""

    WINDOW = auto()
    TAB = auto()


@dataclass(frozen=True, slots=True)
class MoveContent:
    """从所见位置移入普通窗口。来源为空表示取回未挂载内容。"""

    source: Location | None
    destination: Location
    before: str | None = None


@dataclass(frozen=True, slots=True)
class SplitContent:
    """将指定位置的内容拆进新建的单项窗。"""

    source: Location


class StaleTargetError(Exception):
    """实体、原位置或目标锚点已不适用。"""


class Candidate:
    """只在一次同步提交内使用，不能直接替换桌面快照。"""

    def __init__(self, base: Topology) -> None:
        self._base = base
        self._apps = {app.id: app for app in base.instances}
        self._items = dict(base.by_id)
        self._slots = dict(base.attachment.slots)
        self._main = Location(base.root, "main")

    def finish(self) -> Topology:
        """联合校验存活项、所有权和最终挂载。"""
        return Topology(
            self._base.root, tuple(self._apps.values()), tuple(self._items.values()), self._slots
        )

    def _new_id(self) -> str:
        key = uuid4().hex
        if key in self._items or key in self._apps or key == self._base.root:
            raise ValueError("不能覆盖存活的桌面节点")
        return key

    def _create(self, owner: str, role: Role) -> str:
        if owner not in self._apps:
            raise StaleTargetError
        key = self._new_id()
        self._items[key] = DesktopSurface(key, self._apps[owner].entry, role, owner)
        if role is not Role.CONTENT:
            self._slots[self._main] = (*self._slots.get(self._main, ()), key)
        return key

    def launch(self, entry: str) -> None:
        """从已核对的入口创建实例、窗口与可保留的内容。"""
        app = ApplicationInstance(self._new_id(), entry)
        self._apps[app.id] = app
        self.add_tab(self._create(app.id, Role.WINDOW))

    def open_window(self, owner: str, *, restore: bool) -> None:
        """打开空窗，或在零窗时恢复由实例保管的全部内容。"""
        window = self._create(owner, Role.WINDOW)
        if restore:
            self._slots[Location(window, "tabs")] = self._base.owned_by(owner, Role.CONTENT)

    def _window(self, key: str) -> DesktopSurface:
        item = self._items.get(key)
        if item is None or item.role is not Role.WINDOW:
            raise StaleTargetError
        return item

    def add_tab(self, window: str) -> None:
        """为普通窗口创建同来源的新内容。"""
        content = self._create(self._window(window).owner, Role.CONTENT)
        location = Location(window, "tabs")
        self._slots[location] = (*self._slots.get(location, ()), content)

    def _remove(self, keys: set[str]) -> None:
        for key in keys:
            del self._items[key]
        self._slots = {
            location: tuple(item for item in items if item not in keys)
            for location, items in self._slots.items()
            if location.parent not in keys
        }

    def exit(self, instances: set[str]) -> None:
        """按所有权回收，包含所有窗口和脱离窗口的内容。"""
        if not instances.issubset(self._apps):
            raise StaleTargetError
        removed: set[str] = set()
        for key in instances:
            del self._apps[key]
            removed.update(self._base.ownership.descendants_of(key))
        self._remove(removed)

    def close(self, window: str) -> None:
        """只结束指定窗口，移除它的槽并保留原有内容。"""
        item = self._items.get(window)
        if item is None or item.role is Role.CONTENT:
            raise StaleTargetError
        self._remove({window})

    def _detach(self, key: str, source: Location | None) -> str:
        item = self._items.get(key)
        if item is None or item.role is not Role.CONTENT:
            raise StaleTargetError
        if self._base.attachment.parent_of(key) != source:
            raise StaleTargetError
        if source is not None:
            if self._items[source.parent].role is Role.SINGLE_WINDOW:
                self.close(source.parent)
            else:
                self._slots[source] = tuple(i for i in self._slots[source] if i != key)
        return item.owner

    def split(self, key: str, action: SplitContent) -> None:
        """内容沿用原身份，单项窗每次分配独立身份。"""
        if action.source.slot != "tabs":
            raise StaleTargetError
        owner = self._detach(key, action.source)
        window = self._create(owner, Role.SINGLE_WINDOW)
        self._slots[Location(window, "content")] = (key,)

    def move(self, key: str, action: MoveContent) -> None:
        """在同实例内移动或重排，合回时一并结束原单项窗。"""
        owner = self._detach(key, action.source)
        dest = action.destination
        if dest.slot != "tabs" or self._window(dest.parent).owner != owner:
            raise StaleTargetError
        items = self._slots.get(dest, ())
        if action.before is not None and action.before not in items:
            raise StaleTargetError
        index = len(items) if action.before is None else items.index(action.before)
        self._slots[dest] = (*items[:index], key, *items[index:])
