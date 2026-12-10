"""Agent 启动目录和 Workspace 的显式文件授权。"""

import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path, PureWindowsPath

from .storage import SubjectError, Write, transaction
from .validation import request_key, resource_id, revision
from .workspace_store import bump_revision, current_revision
from .workspaces import Workspaces

MAX_ROOTS = 8


@dataclass(frozen=True, slots=True)
class Location:
    """项目内一个 Workspace 和可选的相对子目录。"""

    workspace_id: str
    subpath: str


@dataclass(frozen=True, slots=True)
class Running:
    """由受信宿主确认并固定的一次运行目录。"""

    owner: str
    instance_id: str
    location: Location | None
    cwd: str | None


@dataclass(frozen=True, slots=True)
class Scope:
    """本次调用可以请求的项目目录和当前授权修订。"""

    cwd: Path
    read: tuple[Path, ...]
    write: tuple[Path, ...]
    excluded: tuple[Path, ...]
    revision: int


class WorkspaceRuns:
    """管理每个 Agent 的配置意图及当前有效运行目录。"""

    def __init__(self, workspaces: Workspaces) -> None:
        self._workspaces = workspaces
        self._runs: dict[tuple[str, str], Running] = {}

    def _resolve(self, mounts: dict[str, Path], location: Location) -> str:
        root = mounts.get(location.workspace_id)
        if root is None:
            raise SubjectError("WORKSPACE_UNAVAILABLE", "Agent 的工作挂载不可用")
        target = self._workspaces.location(str(root / location.subpath))
        if not target.is_relative_to(root):
            raise SubjectError("ACCESS_DENIED", "工作目录超出选定的 Workspace")
        return str(target)

    def _mounts(self, db: sqlite3.Connection) -> dict[str, Path]:
        return {
            row["workspace_id"]: Path(row["path"])
            for row in db.execute("SELECT * FROM mounts")
            if self._workspaces.available(row["path"])
        }

    def _roots(
        self, paths: list[str], mounts: dict[str, Path], saved: list[str]
    ) -> tuple[Path, ...]:
        if not isinstance(paths, list) or len(paths) > MAX_ROOTS:
            raise SubjectError("INVALID_ARGUMENT", "Workspace 授权目录列表过长或无效")
        resolved = set()
        for path in paths:
            if isinstance(path, str) and path in saved:
                resolved.add(Path(path))
                continue
            location = self._workspaces.location(path)
            if not any(location.is_relative_to(root) for root in mounts.values()):
                raise SubjectError("ACCESS_DENIED", "授权目录超出项目挂载")
            resolved.add(location)
        return tuple(sorted(resolved))

    def get(self, *, project_id: str, agent_id: str) -> dict:
        """返回已保存的工作目录意图、下次启动路径和当前实例。"""
        agent_id = request_key(agent_id)
        with self._workspaces.open(project_id) as db:
            return self._view(db, project_id, agent_id)

    def _view(self, db: sqlite3.Connection, project_id: str, agent_id: str) -> dict:
        row = db.execute("SELECT * FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
        override = (
            Location(row["workspace_id"], row["subpath"]) if row and row["workspace_id"] else None
        )
        default = db.execute("SELECT workspace_id FROM mounts WHERE is_default = 1").fetchone()
        selected = override or (Location(default[0], ".") if default else None)
        next_start = problem = None
        if selected:
            try:
                next_start = self._resolve(self._mounts(db), selected)
            except SubjectError as exc:
                problem = {"code": exc.code, "message": str(exc)}
        running = self._runs.get((project_id, agent_id))
        return {
            "project_id": project_id,
            "agent_id": agent_id,
            "revision": current_revision(db),
            "override": asdict(override) if override else None,
            "selected": asdict(selected) if selected else None,
            "next_start": next_start,
            "problem": problem,
            "current": running.cwd if running else None,
            "instance_id": running.instance_id if running else None,
            "read_roots": json.loads(row["read_roots"]) if row else [],
            "write_roots": json.loads(row["write_roots"]) if row else [],
        }

    def configure(
        self,
        *,
        project_id: str,
        agent_id: str,
        expected_revision: int,
        override: dict | None,
        read_roots: list[str],
        write_roots: list[str],
    ) -> Write:
        """按项目修订设置启动目录和显式读写根。"""
        request_key(agent_id)
        with self._workspaces.open(project_id, writable=True) as db, transaction(db):
            previous = self._view(db, project_id, agent_id)
            revision(expected_revision, previous["revision"])
            mounts = self._mounts(db)
            cwd = None
            if override is not None:
                if not isinstance(override, dict) or not {"workspace_id"} <= override.keys() <= {
                    "workspace_id",
                    "subpath",
                }:
                    raise SubjectError("INVALID_ARGUMENT", "Agent 工作目录配置无效")
                subpath = override.get("subpath", ".")
                if (
                    not isinstance(subpath, str)
                    or not subpath
                    or "\0" in subpath
                    or Path(subpath).is_absolute()
                    or PureWindowsPath(subpath).drive
                    or ".." in Path(subpath).parts
                ):
                    raise SubjectError("INVALID_ARGUMENT", "工作目录须为 Workspace 内的相对子目录")
                override = {
                    "workspace_id": resource_id(override["workspace_id"]),
                    "subpath": str(Path(subpath)),
                }
                if override != previous["override"]:
                    cwd = Path(self._resolve(mounts, Location(**override)))
            reads = self._roots(read_roots, mounts, previous["read_roots"])
            writes = self._roots(write_roots, mounts, previous["write_roots"])
            if any(not any(write.is_relative_to(read) for read in reads) for write in writes):
                raise SubjectError("ACCESS_DENIED", "写根必须位于同一 Agent 已获授的读根之内")
            added = (set(reads) - set(map(Path, previous["read_roots"]))) | (
                set(writes) - set(map(Path, previous["write_roots"]))
            )
            if added or cwd is not None:
                private = self._workspaces.private_paths(project_id, set(mounts.values()))
                if any(
                    root.is_relative_to(path) or path.is_relative_to(root)
                    for root in added
                    for path in private
                ) or (cwd is not None and any(cwd.is_relative_to(path) for path in private)):
                    raise SubjectError("ACCESS_DENIED", "授权目录或工作目录涉及其他项目的独占路径")
            read, write = list(map(str, reads)), list(map(str, writes))
            if (override, read, write) == (
                previous["override"],
                previous["read_roots"],
                previous["write_roots"],
            ):
                return Write(previous, False)
            db.execute(
                """INSERT INTO agents VALUES (?, ?, ?, ?, ?) ON CONFLICT(agent_id) DO UPDATE
                SET workspace_id = excluded.workspace_id, subpath = excluded.subpath,
                    read_roots = excluded.read_roots, write_roots = excluded.write_roots""",
                (
                    agent_id,
                    override["workspace_id"] if override else None,
                    override["subpath"] if override else None,
                    json.dumps(read),
                    json.dumps(write),
                ),
            )
            bump_revision(db)
            return Write(self._view(db, project_id, agent_id), True)

    def start(self, owner: str, *, project_id: str, agent_id: str, instance_id: str) -> Write:
        """在受信宿主的就绪阶段固定本次运行的工作目录。"""
        request_key(agent_id)
        request_key(instance_id)
        with self._workspaces.open(project_id, writable=True) as db:
            view = self._view(db, project_id, agent_id)
            old = self._runs.get((project_id, agent_id))
            if old is not None:
                self.require(owner, project_id, agent_id, instance_id)
                return Write(view, False)
            if any(key[1] == agent_id for key in self._runs):
                raise SubjectError("ACCESS_DENIED", "Agent 已绑定到其他 Project")
            selected = Location(**view["selected"]) if view["selected"] else None
            self._runs[project_id, agent_id] = Running(
                owner, instance_id, selected, view["next_start"]
            )
            return Write(self._view(db, project_id, agent_id), True)

    def require(self, owner: str, project_id: str, agent_id: str, instance_id: str) -> Running:
        """只接受同一宿主与当前实例提交的调用。"""
        running = self._runs.get((project_id, agent_id))
        if running is None or running.owner != owner or running.instance_id != instance_id:
            raise SubjectError("STALE_AGENT_RUN", "Agent 的 Workspace 运行绑定已失效")
        return running

    def owner_for(self, project_id: str, agent_id: str, instance_id: str) -> str | None:
        """返回 Init 撤回的精确实例当前所持有的运行绑定。"""
        running = self._runs.get((project_id, agent_id))
        return running.owner if running and running.instance_id == instance_id else None

    def stop(self, owner: str, *, project_id: str, agent_id: str, instance_id: str) -> Write:
        """结束指定运行的路径绑定。"""
        self.require(owner, project_id, agent_id, instance_id)
        del self._runs[project_id, agent_id]
        return Write({"instance_id": instance_id, "stopped": True}, True)

    def scope(
        self,
        owner: str,
        project_id: str,
        agent_id: str,
        instance_id: str,
        working_dir: str | None = None,
    ) -> Scope:
        """在固定 cwd 下重新核对挂载与当前授予范围。"""
        running = self.require(owner, project_id, agent_id, instance_id)
        with self._workspaces.open(project_id, writable=True) as db:
            mounts = self._mounts(db)
            if (
                not running.location
                or not running.cwd
                or self._resolve(mounts, running.location) != running.cwd
            ):
                raise SubjectError(
                    "WORKSPACE_UNAVAILABLE", "Agent 的工作目录不可用，请重启或修复挂载"
                )
            if working_dir is not None and (
                not isinstance(working_dir, str)
                or not working_dir
                or PureWindowsPath(working_dir).drive
            ):
                raise SubjectError("INVALID_ARGUMENT", "单次工作目录无效")
            cwd = self._workspaces.location(str(Path(running.cwd) / (working_dir or ".")))
            agent = db.execute("SELECT * FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
            read = self._effective(mounts, agent["read_roots"] if agent else "[]")
            write = tuple(
                root
                for root in self._effective(mounts, agent["write_roots"] if agent else "[]")
                if any(root.is_relative_to(parent) for parent in read)
            )
            excluded = (
                *self._workspaces.protected,
                *self._workspaces.private_paths(project_id, set(mounts.values())),
            )
            if not any(cwd.is_relative_to(root) for root in read):
                raise SubjectError("ACCESS_DENIED", "工作目录超出 Agent 有效读根")
            if any(
                root.is_relative_to(path) or path.is_relative_to(root)
                for root in read
                for path in excluded
            ):
                raise SubjectError("ACCESS_DENIED", "授权范围与其他项目或受保护路径重叠")
            return Scope(cwd, read, write, excluded, current_revision(db))

    def _effective(self, mounts: dict[str, Path], saved: str) -> tuple[Path, ...]:
        return tuple(
            Path(path)
            for path in json.loads(saved)
            if any(Path(path).is_relative_to(root) for root in mounts.values())
            and self._workspaces.available(path)
        )

    def git_roots(
        self, project_id: str, agent_id: str, instance_id: str, workspace_ids: tuple[str, ...]
    ) -> tuple[Scope, dict[str, Path]]:
        """取得活动实例可完整读取的指定 Git 工作树根。"""
        owner = self.owner_for(project_id, agent_id, instance_id)
        if owner is None:
            raise SubjectError("ACCESS_DENIED", "Agent 的 Workspace 运行绑定已失效")
        try:
            scope = self.scope(owner, project_id, agent_id, instance_id)
        except SubjectError as exc:
            if exc.code in ("STALE_AGENT_RUN", "WORKSPACE_UNAVAILABLE", "NOT_FOUND"):
                raise SubjectError("ACCESS_DENIED", "Agent 的 Workspace 读取范围已失效") from exc
            raise
        with self._workspaces.open(project_id, writable=True) as db:
            mounts = self._mounts(db)
            roots = {key: mounts[key] for key in workspace_ids if key in mounts}
        if len(roots) != len(workspace_ids) or any(
            not any(root.is_relative_to(allowed) for allowed in scope.read)
            for root in roots.values()
        ):
            raise SubjectError("ACCESS_DENIED", "Agent 没有指定 Git 工作树的有效读权限")
        return scope, roots
