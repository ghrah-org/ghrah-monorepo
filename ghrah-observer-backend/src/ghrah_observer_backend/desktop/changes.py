# SPDX-License-Identifier: Apache-2.0
"""单条桌面命令的局部候选。复制索引和槽序列，沿用仍存活的实体。"""

from dataclasses import dataclass, replace
from enum import Enum, auto
from uuid import uuid4

from .topology import ApplicationInstance, DesktopSurface, Loan, Role, Topology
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


@dataclass(frozen=True, slots=True)
class Lend:
    """只可从自有普通窗口借入另一个实例的空位。"""

    source: Location
    destination: Location


@dataclass(frozen=True, slots=True)
class Return:
    """归还须同时匹配内容和接纳代次。"""

    binding: str


class StaleTargetError(Exception):
    """实体、原位置或目标锚点已不适用。"""


class Candidate:
    """只在一次同步提交内使用，不能直接替换桌面快照。"""

    def __init__(self, base: Topology) -> None:
        self._base = base
        self._apps = {app.id: app for app in base.instances}
        self._items = dict(base.by_id)
        self._loans = {loan.surface: loan for loan in base.loans}
        self._slots = dict(base.attachment.slots)
        self._main = Location(base.root, "main")

    def finish(self) -> Topology:
        """联合校验存活项、所有权和最终挂载。"""
        return Topology(
            self._base.root,
            tuple(self._apps.values()),
            tuple(self._items.values()),
            self._slots,
            tuple(self._loans.values()),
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

    def launch(self, entry: str, *, native: bool = False, tabbed: bool = False) -> str:
        """原生实例等待显示源报告首窗，Web 实例直接创建窗口和内容。"""
        app = ApplicationInstance(self._new_id(), entry)
        self._apps[app.id] = app
        if not native:
            if tabbed:
                self.add_tab(self._create(app.id, Role.WINDOW))
            else:
                self.single(app.id)
        return app.id

    def single(self, owner: str, content: str | None = None) -> None:
        """单内容应用首次打开、恢复和拆出的独立窗口共用同一挂载方式。"""
        window = self._create(owner, Role.SINGLE_WINDOW)
        if content is None:
            content = self._create(owner, Role.CONTENT)
        self._slots[Location(window, "content")] = (content,)

    def map_native(self, owner: str) -> str:
        """为本次映射创建无子槽的顶层。"""
        return self._create(owner, Role.NATIVE_WINDOW)

    def withdraw(self, owner: str, windows: set[str]) -> None:
        """只撤回该实例已确认消失的原生窗。"""
        if not windows.issubset(self._base.owned_by(owner, Role.NATIVE_WINDOW)):
            raise StaleTargetError
        if windows:
            self._remove(windows)

    def open_window(self, owner: str, *, restore: bool) -> None:
        """打开空窗，或在零窗时仅恢复未挂载的自有内容。"""
        window = self._create(owner, Role.WINDOW)
        if restore:
            self._slots[Location(window, "tabs")] = tuple(
                key for key in self._base.owned_by(owner, Role.CONTENT) if key not in self._loans
            )

    def _window(self, key: str) -> DesktopSurface:
        item = self._items.get(key)
        if item is None or item.role is not Role.WINDOW:
            raise StaleTargetError
        return item

    def _host(self, key: str) -> DesktopSurface:
        item = self._items.get(key)
        if item is None or item.role not in (Role.WINDOW, Role.NATIVE_WINDOW):
            raise StaleTargetError
        return item

    def add_tab(self, window: str) -> None:
        """为普通窗口创建同来源的新内容。"""
        content = self._create(self._window(window).owner, Role.CONTENT)
        location = Location(window, "tabs")
        self._slots[location] = (*self._slots.get(location, ()), content)

    def _remove(self, keys: set[str]) -> None:
        # 先按整个回收集合处理两端，避免把内容归还到同时消失的窗口。
        for loan in tuple(self._loans.values()):
            if loan.surface in keys:
                self._release(loan, restore=False)
            elif loan.destination.parent in keys:
                self._release(
                    loan, restore=loan.origin is not None and loan.origin.parent not in keys
                )
            elif loan.origin and loan.origin.parent in keys:
                self._loans[loan.surface] = replace(loan, origin=None)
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
        if item is None or item.role not in (Role.WINDOW, Role.SINGLE_WINDOW):
            raise StaleTargetError
        self._remove({window})

    def _detach(self, key: str, source: Location | None) -> str:
        item = self._items.get(key)
        if item is None or item.role is not Role.CONTENT:
            raise StaleTargetError
        if key in self._loans or self._base.attachment.parent_of(key) != source:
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
        self.single(owner, key)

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

    def lend(self, key: str, action: Lend, allowed: frozenset[tuple[str, str]]) -> None:
        """核验精确发布对、所见来源和空位，再建立全新接纳。"""
        source, dest = action.source, action.destination
        if source.slot != "tabs" or dest.slot != "guest" or self._slots.get(dest):
            raise StaleTargetError
        host = self._host(dest.parent)
        owner = self._detach(key, source)
        if host.owner == owner or (self._items[key].publication, host.publication) not in allowed:
            raise StaleTargetError
        self._loans[key] = Loan(self._new_id(), key, dest, source)
        self._slots[dest] = (key,)

    def _release(self, loan: Loan, *, restore: bool) -> None:
        del self._loans[loan.surface]
        del self._slots[loan.destination]
        if restore and loan.origin:
            self._slots[loan.origin] = (*self._slots.get(loan.origin, ()), loan.surface)

    def give_back(self, key: str, action: Return) -> None:
        """原窗仍在时追加到原窗，失效时保持未挂载。"""
        loan = self._loans.get(key)
        if loan is None or loan.binding != action.binding:
            raise StaleTargetError
        self._release(loan, restore=True)
