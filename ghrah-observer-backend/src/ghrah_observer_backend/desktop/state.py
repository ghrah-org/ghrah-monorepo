# SPDX-License-Identifier: Apache-2.0
"""桌面实体与双树的唯一写者。目录由登记方发布，空间和焦点留给宿主。"""

from dataclasses import dataclass
from enum import StrEnum
from uuid import uuid4

from ..catalog import Catalog
from .changes import Candidate, Create, Lend, MoveContent, Return, SplitContent, StaleTargetError
from .topology import ApplicationInstance, Role, Topology

PREFERENCES = "@preferences"
EDITOR = "@editor"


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
    action: Action | Create | MoveContent | SplitContent | Lend | Return
    target: str


@dataclass(frozen=True, slots=True)
class Application:
    """桌面 v1 的单窗兼容记录，按需从双树派生。"""

    entry: str
    id: str
    window: str | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    """只读视图保留构造时的目录和应用事实。"""

    catalog: Catalog
    revision: int
    topology: Topology
    lenders: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.topology.loans:
            allowed = self.allowed
            surfaces = self.topology.by_id
            for loan in self.topology.loans:
                pair = (
                    surfaces[loan.surface].publication,
                    surfaces[loan.destination.parent].publication,
                )
                if pair not in allowed:
                    raise ValueError("快照包含未经本次目录允许的接纳关系")

    @property
    def allowed(self) -> frozenset[tuple[str, str]]:
        """将发行版允许的来源绑定到本次目录中的精确根发布。"""
        return frozenset(
            (n.publication, EDITOR)
            for n in self.catalog.nodes
            if n.parent is None and n.component in self.lenders
        )

    @property
    def apps(self) -> tuple[Application, ...]:
        """只投影 v1 可表示的单内容实例，禁止悄悄截掉多窗或额外内容。"""
        if self.topology.loans or self.lenders:
            raise ValueError("桌面 v1 无法表达借还")
        return tuple(self._project(app) for app in self.topology.instances)

    def _project(self, app: ApplicationInstance) -> Application:
        windows = self.topology.windows_of(app.id)
        contents = self.topology.owned_by(app.id, Role.CONTENT)
        if len(windows) > 1 or len(contents) != 1:
            raise ValueError("桌面 v1 无法表达此实例的窗口或内容数量")
        window = windows[0] if windows else None
        if window is not None and self.topology.attachment.children_of(window, "tabs") != contents:
            raise ValueError("桌面 v1 无法表达此内容的挂载位置")
        return Application(app.entry, app.id, window)


def _available(catalog: Catalog, lenders: frozenset[str]) -> set[str]:
    entries = {node.publication for node in catalog.nodes if node.parent is None} | {PREFERENCES}
    if lenders:
        entries.add(EDITOR)
    return entries


class Desktop:
    """每连接一张桌面，命令和目录撤回共用同一份已提交快照。"""

    def __init__(self, catalog: Catalog, *, lenders: frozenset[str] = frozenset()) -> None:
        self._snapshot = Snapshot(catalog, 0, Topology(uuid4().hex, (), (), {}), frozenset(lenders))

    def snapshot(self) -> Snapshot:
        """读取已提交的结构，不执行回收或任何命令。"""
        return self._snapshot

    def _commit(self, catalog: Catalog, topology: Topology) -> None:
        current = self._snapshot
        changed = topology != current.topology
        if changed or catalog.revision != current.catalog.revision:
            self._snapshot = Snapshot(
                catalog, current.revision + int(changed), topology, current.lenders
            )

    def reconcile(self, catalog: Catalog) -> None:
        """接收更新的完整目录，按精确发布一次回收所有失效实例。"""
        current = self._snapshot
        if catalog.revision <= current.catalog.revision:
            return
        available = _available(catalog, current.lenders)
        topology = current.topology
        removed = {app.id for app in topology.instances if app.entry not in available}
        if removed:
            candidate = Candidate(topology)
            candidate.exit(removed)
            topology = candidate.finish()
        self._commit(catalog, topology)

    def execute(self, command: Command) -> Rejection | None:
        """核对两项修订与精确目标，校验两棵树后才发布新快照。"""
        current = self._snapshot
        if command.catalog != current.catalog.revision or command.revision != current.revision:
            return Rejection.STALE_REVISION
        candidate = Candidate(current.topology)
        try:
            if error := self._apply(candidate, command):
                return error
        except StaleTargetError:
            return Rejection.STALE_TARGET
        self._commit(current.catalog, candidate.finish())
        return None

    def _apply(self, candidate: Candidate, command: Command) -> Rejection | None:
        topology = self._snapshot.topology
        action, target = command.action, command.target
        match action:
            case Action.LAUNCH:
                if target not in _available(self._snapshot.catalog, self._snapshot.lenders):
                    return Rejection.STALE_TARGET
                if any(app.entry == target for app in topology.instances):
                    return Rejection.STALE_TARGET
                candidate.launch(target)
            case Action.SHOW:
                if topology.windows_of(target):
                    return Rejection.ALREADY_VISIBLE
                candidate.open_window(target, restore=True)
            case Action.EXIT:
                candidate.exit({target})
            case Action.CLOSE:
                candidate.close(target)
            case Lend():
                candidate.lend(target, action, self._snapshot.allowed)
            case Return():
                candidate.give_back(target, action)
            case _:
                _edit(candidate, action, target)
        return None


def _edit(candidate: Candidate, action: Create | MoveContent | SplitContent, target: str) -> None:
    match action:
        case Create.WINDOW:
            candidate.open_window(target, restore=False)
        case Create.TAB:
            candidate.add_tab(target)
        case SplitContent():
            candidate.split(target, action)
        case MoveContent():
            candidate.move(target, action)
        case _:
            raise StaleTargetError
