# SPDX-License-Identifier: Apache-2.0
"""桌面实体与双树的唯一写者。目录由登记方发布，空间和焦点留给宿主。"""

from dataclasses import dataclass
from enum import StrEnum
from uuid import uuid4

from ..catalog import Catalog
from .applications import Application, Applications
from .changes import Candidate, Create, Lend, MoveContent, Return, SplitContent, StaleTargetError
from .native import NativeFact, NativeSession
from .topology import Role, Topology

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
    action: Action | Create | MoveContent | SplitContent | Lend | Return
    target: str


@dataclass(frozen=True, slots=True)
class Snapshot:
    """只读视图保留构造时的目录和应用事实。"""

    catalog: Catalog
    revision: int
    topology: Topology
    applications: tuple[Application, ...] = ()
    native_entries: frozenset[str] = frozenset()
    sessions: tuple[NativeSession, ...] = ()
    borrow_programs: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        native = {a.id for a in self.topology.instances if a.entry in self.native_entries}
        if len(self.sessions) != len(native) or {s.instance for s in self.sessions} != native:
            raise ValueError("原生实例与会话必须一一对应")
        if any(
            (s.owner in native) != (s.role is Role.NATIVE_WINDOW) for s in self.topology.surfaces
        ):
            raise ValueError("窗口角色与入口类型不符")
        for session in self.sessions:
            owned = self.topology.windows_of(session.instance)
            if len(owned) != len(session.windows) or set(owned) != {
                w.surface for w in session.windows
            }:
                raise ValueError("原生窗口与映射必须一一对应")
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

    def session(self, instance: str) -> NativeSession | None:
        """按本次启动的精确身份读取图形会话。"""
        return next((s for s in self.sessions if s.instance == instance), None)

    @property
    def lenders(self) -> frozenset[str]:
        """允许提供当前选区接收端的精确根发布。"""
        return frozenset(a.entry for a in self.applications if "offer" in a.capabilities)

    @property
    def allowed(self) -> frozenset[tuple[str, str]]:
        """只有不同应用之间可以借还。"""
        hosts = self.hosts
        return frozenset((s, h) for s in self.lenders for h in hosts if s != h)

    @property
    def hosts(self) -> frozenset[str]:
        """接纳能力与文件、标签能力分别授权。"""
        programs = {p.publication for p in self.catalog.programs if p.title in self.borrow_programs}
        return frozenset(
            programs | {a.entry for a in self.applications if "quote" in a.capabilities}
        )


class Desktop:
    """每连接一张桌面，命令和目录撤回共用同一份已提交快照。"""

    def __init__(
        self,
        catalog: Catalog,
        *,
        applications: Applications = Applications(),
        lenders: frozenset[str] = frozenset(),
        tabbed: frozenset[str] = frozenset(),
        native_entries: frozenset[str] = frozenset(),
        borrow_hosts: frozenset[str] = frozenset(),
        borrow_programs: frozenset[str] = frozenset(),
    ) -> None:
        if not native_entries.issubset(catalog.roots):
            raise ValueError("原生入口必须是当前目录中的精确根发布")
        if any(p.publication not in native_entries for p in catalog.programs):
            raise ValueError("选装程序必须绑定适配器")
        self._applications = applications
        self._tabs, self._lenders, self._hosts = tabbed, lenders, borrow_hosts
        catalog = catalog.excluding(applications.incompatible)
        self._snapshot = Snapshot(
            catalog,
            0,
            Topology(uuid4().hex, (), (), {}),
            self._resolve(catalog, native_entries),
            native_entries,
            borrow_programs=borrow_programs,
        )

    def _resolve(self, catalog: Catalog, native: frozenset[str]) -> tuple[Application, ...]:
        return self._applications.resolve(catalog, native, self._tabs, self._lenders, self._hosts)

    def _available(self, catalog: Catalog) -> set[str]:
        return catalog.roots | {PREFERENCES} | {a.entry for a in self._applications.bundled}

    def snapshot(self) -> Snapshot:
        """读取已提交的结构，不执行回收或任何命令。"""
        return self._snapshot

    def _has_tabs(self, entry: str) -> bool:
        return any(
            a.entry == entry and "tabs" in a.capabilities for a in self._snapshot.applications
        )

    def _commit(
        self, catalog: Catalog, topology: Topology, sessions: dict[str, NativeSession]
    ) -> None:
        current = self._snapshot
        changed = topology != current.topology
        active = tuple(sessions.values())
        if changed or catalog.revision != current.catalog.revision or active != current.sessions:
            entries = current.native_entries
            resolved = current.applications
            if catalog.revision != current.catalog.revision:
                entries = entries.intersection(catalog.roots)
                resolved = self._resolve(catalog, entries)
            self._snapshot = Snapshot(
                catalog,
                current.revision + int(changed),
                topology if changed else current.topology,
                resolved,
                entries,
                active,
                current.borrow_programs,
            )

    def observe(self, instance: str, fact: NativeFact) -> Rejection | None:
        """仅供受信图形适配器及监督方使用，联合提交会话与双树。"""
        current = self._snapshot
        session = current.session(instance)
        if session is None:
            return Rejection.STALE_TARGET
        candidate = Candidate(current.topology)
        sessions = {s.instance: s for s in current.sessions}
        try:
            updated = session.observe(candidate, fact)
        except StaleTargetError:
            return Rejection.STALE_TARGET
        if updated is None:
            del sessions[instance]
        else:
            sessions[instance] = updated
        self._commit(current.catalog, candidate.finish(), sessions)
        return None

    def reconcile(self, catalog: Catalog) -> None:
        """接收更新的完整目录，按精确发布一次回收所有失效实例。"""
        current = self._snapshot
        if catalog.revision <= current.catalog.revision:
            return
        catalog = catalog.excluding(self._applications.incompatible)
        available = self._available(catalog)
        topology = current.topology
        removed = {app.id for app in topology.instances if app.entry not in available}
        if removed:
            candidate = Candidate(topology)
            candidate.exit(removed)
            topology = candidate.finish()
        self._commit(
            catalog,
            topology,
            {s.instance: s for s in current.sessions if s.instance not in removed},
        )

    def execute(self, command: Command) -> Rejection | None:
        """核对两项修订与精确目标，校验两棵树后才发布新快照。"""
        current = self._snapshot
        if command.catalog != current.catalog.revision or command.revision != current.revision:
            return Rejection.STALE_REVISION
        candidate = Candidate(current.topology)
        sessions = {s.instance: s for s in current.sessions}
        try:
            if error := self._apply(candidate, command, sessions):
                return error
        except StaleTargetError:
            return Rejection.STALE_TARGET
        self._commit(current.catalog, candidate.finish(), sessions)
        return None

    def _launch(self, candidate: Candidate, entry: str, sessions: dict[str, NativeSession]) -> None:
        snapshot = self._snapshot
        if entry not in self._available(snapshot.catalog) or any(
            app.entry == entry for app in snapshot.topology.instances
        ):
            raise StaleTargetError
        native = entry in snapshot.native_entries
        instance = candidate.launch(entry, native=native, tabbed=self._has_tabs(entry))
        if native:
            sessions[instance] = NativeSession(instance)

    def _open_window(self, candidate: Candidate, target: str, *, restore: bool) -> Rejection | None:
        topology = self._snapshot.topology
        app = next((a for a in topology.instances if a.id == target), None)
        if not app or app.entry in self._snapshot.native_entries:
            return Rejection.STALE_TARGET
        if restore and topology.windows_of(target):
            return Rejection.ALREADY_VISIBLE
        if self._has_tabs(app.entry):
            candidate.open_window(target, restore=restore)
        elif restore:
            (content,) = topology.owned_by(target, Role.CONTENT)
            candidate.single(target, content)
        else:
            return Rejection.STALE_TARGET
        return None

    def _apply(
        self, candidate: Candidate, command: Command, sessions: dict[str, NativeSession]
    ) -> Rejection | None:
        topology = self._snapshot.topology
        action, target = command.action, command.target
        match action:
            case Action.LAUNCH:
                self._launch(candidate, target, sessions)
            case Action.EXIT if target in sessions:
                sessions[target] = sessions[target].request(target)
            case Action.CLOSE if (
                window := topology.by_id.get(target)
            ) and window.owner in sessions:
                sessions[window.owner] = sessions[window.owner].request(target)
            case Action.SHOW | Create.WINDOW:
                return self._open_window(candidate, target, restore=action is Action.SHOW)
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
        case Create.TAB:
            candidate.add_tab(target)
        case SplitContent():
            candidate.split(target, action)
        case MoveContent():
            candidate.move(target, action)
        case _:
            raise StaleTargetError
