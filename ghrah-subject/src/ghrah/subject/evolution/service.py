# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 管理面服务。

把 ``ghrah.subject.evolution.core`` 的任务能力包装成 Web 可用的创建/启动/查询接口；任务在
后台线程执行，HTTP 只返回句柄。默认只跑采集链（轨迹 → 目标识别 → 参与分析），
完整补丁/评测留给后续切片。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from ghrah.subject.evolution.catalog import EvolutionCatalog
from ghrah.subject.evolution.core import (
    AbilityBase,
    ChatFormatCompletion,
    MemberBase,
    ModelMemberJudge,
    ModelPatchJudge,
    P0Judge,
    TaskLayout,
    TaskNotFoundError,
    TaskStore,
    adopt_task,
    create_task,
    rollback_task,
    run_task,
    run_task_end_to_end,
)
from ghrah.subject.evolution.core.domain.errors import EvolutionError
from ghrah.subject.evolution.core.tasks.report import write_task_report

__all__ = ["EvolutionConfig", "EvolutionService"]

logger = logging.getLogger(__name__)

_DEFAULT_MODEL = "deepseek-v4.1-flash-阿里云"


@dataclass(frozen=True, slots=True)
class EvolutionConfig:
    """服务级配置；路径来自环境变量，便于本地起服务。"""

    root: Path
    default_model: str = _DEFAULT_MODEL
    projects_root: Path | None = None
    ability_roots: tuple[Path, ...] = ()
    install_root: Path | None = None
    mode: str = "ingest"
    api_token: str | None = None

    @classmethod
    def from_env(cls) -> EvolutionConfig:
        import os

        root = Path(os.environ.get("GHRAH_EVOLUTION_ROOT", "~/.ghrah/evolution")).expanduser()
        model = os.environ.get("GHRAH_EVOLUTION_MODEL_ENDPOINT", _DEFAULT_MODEL)
        mode = os.environ.get("GHRAH_EVOLUTION_MODE", "ingest")
        api_token = os.environ.get("GHRAH_EVOLUTION_API_TOKEN") or None
        projects_root = Path(
            os.environ.get("GHRAH_EVOLUTION_PROJECTS_ROOT", "~/.ghrah/workbench/data/projects")
        ).expanduser()
        raw_roots = os.environ.get("GHRAH_EVOLUTION_ABILITY_ROOTS", "~/.ghrah/workbench/ability")
        install_root = Path(
            os.environ.get("GHRAH_EVOLUTION_INSTALL_ROOT", "~/.ghrah/workbench/ability")
        ).expanduser()
        ability_roots = tuple(
            Path(part).expanduser().resolve()
            for part in raw_roots.split(os.pathsep)
            if part.strip()
        )
        return cls(
            root=root.resolve(),
            default_model=model,
            projects_root=projects_root.resolve(),
            ability_roots=ability_roots,
            install_root=install_root.resolve(),
            mode=mode,
            api_token=api_token,
        )


def _ensure_within(path: Path, roots: tuple[Path, ...], label: str) -> None:
    if not roots:
        return
    resolved = path.resolve()
    if not any(resolved.is_relative_to(root.resolve()) for root in roots):
        raise ValueError(f"{label} 不在允许的根目录内: {path}")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _safe_task_id(value: str | None) -> str:
    if value is None:
        return "evo-" + datetime.now(UTC).strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
    text = value.strip()
    if not text or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for char in text):
        raise ValueError("task_id 只允许小写字母、数字、-、_")
    return text


def _file_digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_digest(root: Path) -> str:
    """与 platform 的 sha256-tree-v1 同构的本地副本；Subject 不 import Core。"""
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        if ".git" in path.parts or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(root).as_posix()
        digest.update(f"file\0{relative}\0{_file_digest(path)}\n".encode())
    return "sha256:" + digest.hexdigest()


def _resolve_member_path(package_root: Path, relative: str) -> Path | None:
    """manifest 里的 path 可能是相对安装根，也可能是包根；取能落盘的后缀。"""
    parts = Path(relative).parts
    for start in range(len(parts)):
        candidate = package_root.joinpath(*parts[start:])
        if candidate.is_file():
            return candidate
    return None


def _ability_base(package_root: Path) -> AbilityBase:
    definition_path = package_root / "ability.yaml"
    if not definition_path.is_file():
        raise ValueError(f"ability.yaml 不存在: {definition_path}")
    manifest = yaml.safe_load(definition_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("ability.yaml 不是映射")
    identity = manifest.get("identity")
    if not isinstance(identity, dict):
        raise ValueError("ability.yaml 缺少 identity")
    namespace = str(identity.get("namespace", ""))
    name = str(identity.get("name", ""))
    version = str(identity.get("version", ""))
    if not namespace or not name or not version:
        raise ValueError("ability identity 不完整")
    members: list[MemberBase] = []
    for item in manifest.get("members", []):
        if not isinstance(item, dict):
            continue
        member = str(item.get("member") or "")
        key = member.split(".")[-1] if member else str(item.get("name") or "")
        if not key:
            continue
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        relative = data.get("path") if isinstance(data.get("path"), str) else None
        path = _resolve_member_path(package_root, relative) if relative else None
        sha = _file_digest(path) if path is not None else "sha256:" + "0" * 64
        members.append(MemberBase(key=key, type=str(item.get("type") or "unknown"), sha256=sha))
    return AbilityBase(
        full_name=f"{namespace}.{name}",
        version=version,
        digest=_tree_digest(package_root),
        package_root=package_root.resolve(),
        members=tuple(members),
    )


def _check_report(package_root: Path, ability: AbilityBase) -> dict[str, Any]:
    """Subject 侧真实完整性检查：manifest、成员文件、路径与摘要。"""
    definition_path = package_root / "ability.yaml"
    manifest = yaml.safe_load(definition_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("ability.yaml 不是映射")
    missing: list[str] = []
    checked = 0
    for item in manifest.get("members", []):
        if not isinstance(item, dict):
            continue
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        relative = data.get("path")
        if not isinstance(relative, str) or not relative:
            continue
        checked += 1
        if _resolve_member_path(package_root, relative) is None:
            missing.append(relative)
    if missing:
        raise ValueError(f"ability 包成员文件缺失: {', '.join(missing)}")
    zero_members = [member.key for member in ability.members if member.sha256.endswith("0" * 64)]
    if zero_members:
        raise ValueError(f"ability 成员缺少可读文件: {', '.join(zero_members)}")
    return {
        "check_id": "subject.ability-integrity/v1",
        "sha256": ability.digest,
        "admissible_for_evolution": True,
        "verdict": "admit",
        "warnings": [],
        "checked_members": checked,
    }


class EvolutionService:
    """进程内任务服务；后台 job 句柄只活在本进程。"""

    def __init__(
        self,
        config: EvolutionConfig,
        *,
        project_store: Any | None = None,
        project_store_provider: Any | None = None,
    ) -> None:
        self.config = config
        self._jobs: dict[str, asyncio.Task[None]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._trajectory_cache: tuple[float, list[dict[str, Any]]] | None = None
        self.catalog = EvolutionCatalog(
            project_store=project_store,
            project_store_provider=project_store_provider,
            ability_roots=config.ability_roots,
        )

    def _write_request(
        self,
        task_id: str,
        *,
        source: Path,
        package_root: Path,
        model_endpoint: str | None,
        session_ids: tuple[str, ...] | None = None,
        selections: list[dict[str, str]] | None = None,
        mode: str | None = None,
    ) -> None:
        layout = TaskLayout(self.config.root / task_id)
        layout.root.mkdir(parents=True, exist_ok=True)
        payload_selections = list(selections or [])
        sources = list(dict.fromkeys(str(item["source_db"]) for item in payload_selections)) or [
            str(source)
        ]
        (layout.root / "api_request.json").write_text(
            json.dumps(
                {
                    "source_db": str(source),
                    "sources": sources,
                    "ability_root": str(package_root),
                    "model_endpoint": model_endpoint or self.config.default_model,
                    "session_ids": list(session_ids or ()),
                    "selections": payload_selections,
                    "mode": mode or self.config.mode,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def create(
        self,
        *,
        source_db: str,
        ability_root: str,
        model_endpoint: str | None = None,
        task_id: str | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        source = Path(source_db).expanduser().resolve()
        package_root = Path(ability_root).expanduser().resolve()
        if not source.is_file():
            raise ValueError(f"source_db 不存在: {source}")
        if not package_root.is_dir():
            raise ValueError(f"ability_root 不存在: {package_root}")
        source_roots = (self.config.projects_root,) if self.config.projects_root else ()
        ability_roots = tuple(
            root
            for root in (*self.config.ability_roots, self.config.install_root)
            if root is not None
        )
        _ensure_within(source, source_roots, "source_db")
        _ensure_within(package_root, ability_roots, "ability_root")
        ability = _ability_base(package_root)
        report = _check_report(package_root, ability)
        resolved_task_id = _safe_task_id(task_id)
        record = create_task(
            task_id=resolved_task_id,
            ability=ability,
            source=source,
            check_report=report,
            out_root=self.config.root,
            created_at=_now(),
        )
        self._write_request(
            resolved_task_id,
            source=source,
            package_root=package_root,
            model_endpoint=model_endpoint,
            mode=mode,
        )
        return self.get(record.task_id)

    async def create_from_catalog(
        self,
        *,
        session_ids: list[str] | None = None,
        selections: list[dict[str, str]] | None = None,
        ability_full_name: str,
        model_endpoint: str | None = None,
        task_id: str | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        selection_ids = tuple(dict.fromkeys(session_ids or []))
        selection_pairs = tuple(
            (str(item["project_id"]), str(item["session_id"])) for item in (selections or [])
        )
        trajectories = await self.catalog.resolve_trajectories(
            selection_ids,
            selections=selection_pairs,
        )
        selected_ability = self.catalog.resolve_ability(ability_full_name)
        package_root = Path(str(selected_ability["package_root"]))
        ability = _ability_base(package_root)
        if ability.full_name != ability_full_name:
            raise ValueError(
                f"ability 解析不一致: 选择 {ability_full_name}，包内 {ability.full_name}"
            )
        report = _check_report(package_root, ability)
        resolved_task_id = _safe_task_id(task_id)
        selected = [
            {
                "project_id": item.project_id,
                "session_id": item.session_id,
                "source_db": str(item.source_db),
            }
            for item in trajectories
        ]
        source = trajectories[0].source_db
        record = create_task(
            task_id=resolved_task_id,
            ability=ability,
            source=source,
            check_report=report,
            out_root=self.config.root,
            created_at=_now(),
            session_ids=tuple(item.session_id for item in trajectories),
            selections=selected,
        )
        self._write_request(
            resolved_task_id,
            source=source,
            package_root=package_root,
            model_endpoint=model_endpoint,
            session_ids=tuple(item.session_id for item in trajectories),
            selections=selected,
            mode=mode,
        )
        return self.get(record.task_id)

    async def list_trajectories(
        self,
        *,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        now = time.monotonic()
        if self._trajectory_cache is None or now - self._trajectory_cache[0] > 10:
            items = await self.catalog.list_trajectories()
            payload = [
                {
                    "session_id": item.session_id,
                    "project_id": item.project_id,
                    "project_name": item.project_name,
                    "branch_id": item.branch_id,
                    "title": item.title,
                    "node_count": item.node_count,
                    "started_at": item.started_at,
                    "updated_at": item.updated_at,
                    "ability_names": list(item.ability_names),
                    "source_db": str(item.source_db),
                }
                for item in items
            ]
            self._trajectory_cache = (now, payload)
        payload = self._trajectory_cache[1]
        start = max(0, offset)
        return payload[start : start + max(1, min(limit, 500))]

    async def list_abilities(self) -> list[dict[str, Any]]:
        return self.catalog.list_abilities()

    def list_models(self) -> list[dict[str, Any]]:
        """当前 agentconf 中可用的模型 endpoint，供页面下拉。"""
        try:
            from agentconf import AgentsConfig
        except ImportError:
            return []
        return [
            {
                "name": endpoint.name,
                "model_name": endpoint.model_name,
                "api_format": endpoint.api_format,
            }
            for endpoint in AgentsConfig().list_model_endpoints()
            if endpoint.model_type == "llm"
        ]

    def list_tasks(self) -> list[dict[str, Any]]:
        if not self.config.root.is_dir():
            return []
        items: list[dict[str, Any]] = []
        for directory in sorted(self.config.root.iterdir()):
            if not directory.is_dir() or not (directory / "task.json").is_file():
                continue
            try:
                items.append(self.get(directory.name))
            except TaskNotFoundError, ValueError, OSError:
                continue
        items.sort(key=lambda item: str(item.get("created_at", "")), reverse=True)
        return items

    def get(self, task_id: str) -> dict[str, Any]:
        layout = TaskLayout(self.config.root / task_id)
        if not layout.task_json.is_file():
            raise TaskNotFoundError(f"任务不存在: {task_id}")
        with TaskStore(layout.task_db) as store:
            task = store.get_task(task_id)
            subtasks = store.list_subtasks(task_id)
        snapshot = json.loads(layout.task_json.read_text(encoding="utf-8"))
        goals = _read_json(layout.ingest / "goal_report.json")
        participation = _read_json(layout.participation_json)
        eval_split = _read_json(layout.eval_split_json)
        outcomes = len(list(layout.outcomes.glob("*.json"))) if layout.outcomes.is_dir() else 0
        run_result = _read_json(layout.root / "run_result.json")
        report = _read_json(layout.root / "report.json")
        run_error = _read_json(layout.root / "run_error.json")
        evaluation = _read_yaml(layout.evaluation_yaml)
        goal_records: list[dict[str, Any]] = []
        for ref in (snapshot.get("pool") or {}).get("refs", []):
            traj_id = str(ref.get("traj_id") or "")
            if not traj_id:
                continue
            payload = _read_json(layout.trajectories / traj_id / "goal.json")
            if not isinstance(payload, dict):
                continue
            goal_records.append(
                {
                    "traj_id": traj_id,
                    "session_id": ref.get("session_id"),
                    "relevant": payload.get("relevant"),
                    "filter_status": payload.get("filter_status"),
                    "task_type": payload.get("task_type"),
                    "confidence": payload.get("confidence"),
                    "main_goal": payload.get("main_goal"),
                    "rationale": payload.get("rationale"),
                }
            )
        candidate_files = (
            sorted(path.name for path in layout.candidate.iterdir() if path.is_file())
            if layout.candidate.is_dir()
            else []
        )
        artifact_files = [
            {
                "path": path.relative_to(layout.root).as_posix(),
                "size": path.stat().st_size,
            }
            for path in sorted(layout.root.rglob("*"))
            if path.is_file()
        ][:200]
        job = self._jobs.get(task_id)
        return {
            "task_id": task.task_id,
            "status": task.status,
            "error_code": task.error_code,
            "ability": snapshot.get("ability", {}),
            "created_at": task.created_at,
            "started_at": task.started_at,
            "result_version": task.result_version,
            "pool": snapshot.get("pool", {}),
            "goal_report": goals,
            "goal_records": goal_records,
            "participation": participation,
            "eval_split": eval_split,
            "outcome_count": outcomes,
            "subtasks": [
                {
                    "member_key": item.member_key,
                    "member_type": item.member_type,
                    "status": item.status,
                    "attempts": item.attempts,
                    "last_error": item.last_error,
                }
                for item in subtasks
            ],
            "job": "running" if job is not None and not job.done() else "idle",
            "run_result": run_result,
            "report": report,
            "run_error": run_error,
            "run_cancelled": _read_json(layout.root / "run_cancelled.json"),
            "adoption": _read_json(layout.root / "adoption.json"),
            "candidate": layout.candidate.is_dir(),
            "candidate_files": candidate_files,
            "artifacts": artifact_files,
            "evaluation": evaluation,
            "decision": (evaluation or {}).get("decision")
            if isinstance(evaluation, dict)
            else None,
        }

    async def start(self, task_id: str) -> dict[str, Any]:
        layout = TaskLayout(self.config.root / task_id)
        if not layout.task_json.is_file():
            raise TaskNotFoundError(f"任务不存在: {task_id}")
        logger.info("[evolution:%s] start requested", task_id)
        existing = self._jobs.get(task_id)
        if existing is not None and not existing.done():
            return {"task_id": task_id, "job": "running"}
        with TaskStore(layout.task_db) as store:
            task = store.get_task(task_id)
            if task.status == "created":
                store.enqueue_task(task_id)
            elif task.status != "queued":
                return {
                    "task_id": task_id,
                    "job": "not_pending",
                    "status": task.status,
                }
        if not self.claim_task(task_id):
            with TaskStore(layout.task_db) as store:
                status = store.get_task(task_id).status
            if status in {
                "queued",
                "ingesting",
                "analyzing",
                "running",
                "aggregating",
                "evaluating",
            }:
                return {"task_id": task_id, "job": "queued", "status": status}
            return {"task_id": task_id, "job": "not_pending", "status": status}
        asyncio.create_task(self.execute_claim(task_id))
        logger.info("[evolution:%s] queued for execution", task_id)
        return {"task_id": task_id, "job": "queued"}

    async def retry(self, task_id: str) -> dict[str, Any]:
        """原地重置 failed 任务并重新启动。"""
        layout = TaskLayout(self.config.root / task_id)
        if not layout.task_json.is_file():
            raise TaskNotFoundError(f"任务不存在: {task_id}")
        logger.info("[evolution:%s] retry requested", task_id)
        existing = self._jobs.get(task_id)
        if existing is not None and not existing.done():
            return {"task_id": task_id, "job": "running"}
        with TaskStore(layout.task_db) as store:
            task = store.get_task(task_id)
            if task.status != "failed":
                return {"task_id": task_id, "job": "not_pending", "status": task.status}
            if not store.reset_failed_task(task_id):
                return {"task_id": task_id, "job": "not_pending"}
        self._clear_retry_artifacts(layout)
        logger.info("[evolution:%s] retry reset complete", task_id)
        return await self.start(task_id)

    @staticmethod
    def _clear_retry_artifacts(layout: TaskLayout) -> None:
        """删除上次失败留下的阶段产物，保留 task.json / api_request.json / db。"""
        paths = (
            layout.outcomes,
            layout.relevance_jsonl,
            layout.excluded_jsonl,
            layout.goal_report,
            layout.participation_json,
            layout.eval_split_json,
            layout.trajectories,
            layout.members,
            layout.pending,
            layout.candidate,
            layout.delta_yaml,
            layout.evaluation_yaml,
            layout.root / "adoption.json",
            layout.root / "run_result.json",
            layout.root / "run_error.json",
            layout.root / "run_cancelled.json",
        )
        for path in paths:
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()
        layout.ensure()

    def claim_task(self, task_id: str) -> bool:
        """把 queued 任务原子地置为 ingesting；worker 与启动接口共用。"""
        layout = TaskLayout(self.config.root / task_id)
        if not layout.task_db.is_file():
            return False
        with TaskStore(layout.task_db) as store:
            return store.claim_task(task_id, started_at=_now())

    def claim_next(self) -> str | None:
        """扫描持久化任务库，返回并领取一个待执行任务。"""
        if not self.config.root.is_dir():
            return None
        for directory in sorted(self.config.root.iterdir()):
            if not directory.is_dir() or not (directory / "task.json").is_file():
                continue
            task_id = directory.name
            if task_id in self._jobs and not self._jobs[task_id].done():
                continue
            try:
                if self.claim_task(task_id):
                    return task_id
            except TaskNotFoundError, ValueError, OSError:
                continue
        return None

    def recover_orphans(self) -> int:
        """把上次进程留下的中间状态任务重新放回 queued。

        单进程 worker 启动时没有活动执行者，``ingesting`` 到 ``evaluating``
        都是孤儿；放回队列后由 worker 继续执行。
        """
        if not self.config.root.is_dir():
            return 0
        recovered = 0
        for directory in sorted(self.config.root.iterdir()):
            if not directory.is_dir() or not (directory / "task.json").is_file():
                continue
            task_db = directory / "evolution.db"
            if not task_db.is_file():
                continue
            if any(
                (directory / name).is_file()
                for name in ("run_result.json", "run_error.json", "run_cancelled.json")
            ):
                continue
            try:
                with TaskStore(task_db) as store:
                    task = store.get_task(directory.name)
                    if task.status in {
                        "ingesting",
                        "analyzing",
                        "running",
                        "aggregating",
                        "evaluating",
                    }:
                        store.update_task(
                            directory.name,
                            status="queued",
                            started_at=None,
                            finished_at=None,
                            running_since=None,
                            error_code="worker_restarted",
                        )
                        recovered += 1
            except TaskNotFoundError, ValueError, OSError:
                continue
        return recovered

    async def execute_claim(self, task_id: str) -> None:
        """执行已领取任务；worker 与手动 run 共用同一执行路径。"""
        self._cancel_events[task_id] = threading.Event()
        job = asyncio.create_task(asyncio.to_thread(self._run_sync, task_id))
        self._jobs[task_id] = job
        try:
            await job
        finally:
            self._jobs.pop(task_id, None)

    async def adopt(self, task_id: str) -> dict[str, Any]:
        if self.config.install_root is None:
            raise ValueError("未配置 install_root，无法采纳")
        return await asyncio.to_thread(
            adopt_task,
            task_id,
            root=self.config.root,
            install_root=self.config.install_root,
        )

    async def rollback(self, task_id: str) -> dict[str, Any]:
        if self.config.install_root is None:
            raise ValueError("未配置 install_root，无法回退")
        return await asyncio.to_thread(
            rollback_task,
            task_id,
            root=self.config.root,
            install_root=self.config.install_root,
        )

    def artifact_path(self, task_id: str, relative: str) -> Path:
        """解析任务产物路径；拒绝越界访问。"""
        root = (self.config.root / task_id).resolve()
        target = (root / relative).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise TaskNotFoundError(f"产物不存在: {relative}")
        return target

    async def cancel(self, task_id: str) -> dict[str, Any]:
        layout = TaskLayout(self.config.root / task_id)
        if not layout.task_json.is_file():
            raise TaskNotFoundError(f"任务不存在: {task_id}")
        event = self._cancel_events.get(task_id)
        job = self._jobs.get(task_id)
        if event is None or job is None or job.done():
            return {"task_id": task_id, "cancelled": False, "reason": "not_running"}
        event.set()
        return {"task_id": task_id, "cancelled": True}

    def _run_sync(self, task_id: str) -> None:
        layout = TaskLayout(self.config.root / task_id)
        request = _read_json(layout.root / "api_request.json") or {}
        endpoint = str(request.get("model_endpoint") or self.config.default_model)
        mode = str(request.get("mode") or self.config.mode)
        cancel_event = self._cancel_events.get(task_id) or threading.Event()
        logger.info("[evolution:%s] run start mode=%s endpoint=%s", task_id, mode, endpoint)
        try:
            from agentconf import AgentsConfig
            from ghrah.llm.factory import LLMFactory

            resolved = AgentsConfig().resolve_model_endpoint(endpoint)
            chat_format = LLMFactory.create(resolved)
            completion = ChatFormatCompletion(chat_format)
            goal_judge = P0Judge(completion, model=chat_format.model)
            if mode == "full":
                result = run_task_end_to_end(
                    task_id,
                    root=self.config.root,
                    goal_judge=goal_judge,
                    member_judge=ModelMemberJudge(completion, model=chat_format.model),
                    patch_judge=ModelPatchJudge(completion, model=chat_format.model),
                    should_cancel=cancel_event.is_set,
                    install_root=self.config.install_root,
                    auto_adopt=True,
                )
                summary = {
                    "mode": "full",
                    "status": result.get("status"),
                    "decision": result.get("decision"),
                    "aggregate": _aggregate_summary(result.get("aggregate")),
                    "evaluation": _evaluation_summary(result.get("evaluation")),
                    "finished_at": _now(),
                }
            else:
                result = run_task(task_id, out_root=self.config.root, judge=goal_judge)
                ingest_status = str(result.get("status") or "rejected")
                if ingest_status == "running":
                    with TaskStore(layout.task_db) as store:
                        store.update_task(task_id, status="done")
                    ingest_status = "done"
                    result["status"] = ingest_status
                write_task_report(
                    task_id,
                    root=self.config.root,
                    mode="ingest",
                    status=ingest_status,
                    decision=ingest_status,
                )
                summary = {
                    "mode": "ingest",
                    "status": ingest_status,
                    "goal_report": _goal_summary(result.get("goal_report")),
                    "participation": (result.get("participation") or {}).get("summary"),
                    "finished_at": _now(),
                }
            logger.info(
                "[evolution:%s] run finished status=%s decision=%s",
                task_id,
                result.get("status"),
                result.get("decision"),
            )
            (layout.root / "run_result.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001 - 后台任务必须留痕
            logger.exception("[evolution:%s] run failed: %s", task_id, exc)
            if cancel_event.is_set():
                (layout.root / "run_cancelled.json").write_text(
                    json.dumps({"cancelled": True, "at": _now()}, ensure_ascii=False, indent=2)
                    + "\n",
                    encoding="utf-8",
                )
                try:
                    with TaskStore(layout.task_db) as store:
                        store.update_task(
                            task_id,
                            status="rejected",
                            error_code="cancelled",
                        )
                except EvolutionError:
                    pass
                write_task_report(
                    task_id,
                    root=self.config.root,
                    mode=mode,
                    status="rejected",
                    decision="cancelled",
                    error="任务已取消",
                )
                return
            (layout.root / "run_error.json").write_text(
                json.dumps(
                    {"error": type(exc).__name__, "message": str(exc), "at": _now()},
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            try:
                with TaskStore(layout.task_db) as store:
                    store.update_task(task_id, status="failed", error_code="run_error")
            except EvolutionError:
                pass
            write_task_report(
                task_id,
                root=self.config.root,
                mode=mode,
                status="failed",
                decision="failed",
                error=f"{type(exc).__name__}: {exc}",
            )


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def _read_yaml(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return None


def _goal_summary(report: Any) -> dict[str, Any] | None:
    if report is None:
        return None
    return {
        "total": report.total,
        "included": len(report.included),
        "excluded": len(report.excluded),
        "needs_review": len(report.needs_review),
        "status": report.status,
        "error_code": report.error_code,
        "excluded_ratio": report.excluded_ratio,
    }


def _aggregate_summary(aggregate: Any) -> dict[str, Any] | None:
    if not isinstance(aggregate, dict):
        return None
    return {
        key: aggregate.get(key)
        for key in ("status", "error_code", "candidate_dir", "decision")
        if key in aggregate
    }


def _evaluation_summary(evaluation: Any) -> dict[str, Any] | None:
    if not isinstance(evaluation, dict):
        return None
    return {
        key: evaluation.get(key)
        for key in ("decision", "score", "status", "error_code", "gates")
        if key in evaluation
    }
