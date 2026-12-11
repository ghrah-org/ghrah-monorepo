# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 管理面服务。

把 ``ghrah.subject.evolution.core`` 的任务能力包装成 Web 可用的创建/启动/查询接口。
任务事实统一落在 ``<root>/evolution.db``：``tasks`` 负责任务管理，``task_context``
保存公共输入，``task_state`` 保存五个阶段的中间产物。服务层不再读写任务目录。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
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
    ModelClusterJudge,
    ModelLabelJudge,
    ModelMemberJudge,
    ModelPatchJudge,
    ModelPatchReducer,
    P0Judge,
    TaskNotFoundError,
    TaskStore,
    create_task,
    rollback_task,
    run_task_end_to_end,
)
from ghrah.subject.evolution.core.domain.errors import EvolutionError, TaskStateError
from ghrah.subject.evolution.core.tasks.report import build_report_from_states

__all__ = ["EvolutionConfig", "EvolutionService"]

logger = logging.getLogger(__name__)

_DEFAULT_MODEL = "deepseek-v4.1-flash-阿里云"
_ACTIVE_STATUSES = frozenset({"ingesting", "analyzing", "running", "aggregating", "evaluating"})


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


_STAGE_ORDER = ("ingest", "analysis", "synthesis", "aggregate", "evaluation")


def _duration_ms(started_at: str | None, finished_at: str | None) -> int | None:
    """由任务时间戳派生毫秒时长；缺失或非法时返回 None。"""
    if not started_at or not finished_at:
        return None
    try:
        start = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        end = datetime.fromisoformat(finished_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    return max(0, int((end - start).total_seconds() * 1000))


def _encode_cursor(created_at: str, task_id: str) -> str:
    raw = json.dumps([created_at, task_id], ensure_ascii=False, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(value: str) -> tuple[str, str]:
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        payload = json.loads(raw)
    except (binascii.Error, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("cursor 非法") from exc
    if (
        not isinstance(payload, list)
        or len(payload) != 2
        or not all(isinstance(item, str) and item for item in payload)
    ):
        raise ValueError("cursor 非法")
    return payload[0], payload[1]


def _build_members(
    context: dict[str, Any],
    subtasks: list[Any],
    analysis: dict[str, Any] | None,
    synthesis: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """把 context/subtasks/analysis/synthesis 的成员视图合并成页面索引。"""
    subtask_by_key = {item.member_key: item for item in subtasks}
    analysis_by_key = {
        str(item.get("member_key")): item
        for item in (analysis or {}).get("members", [])
        if isinstance(item, dict)
    }
    synthesis_by_key = {
        str(item.get("member_key")): item
        for item in (synthesis or {}).get("members", [])
        if isinstance(item, dict)
    }
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in context.get("members", []):
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        if not key or key in seen:
            continue
        seen.add(key)
        ordered.append(item)
    for key in subtask_by_key:
        if key not in seen:
            seen.add(key)
            ordered.append({"key": key})

    members: list[dict[str, Any]] = []
    for item in ordered:
        key = str(item.get("key"))
        subtask = subtask_by_key.get(key)
        analysis_item = analysis_by_key.get(key)
        synthesis_item = synthesis_by_key.get(key)
        records = (analysis_item or {}).get("records", [])
        rejected = (analysis_item or {}).get("rejected", [])
        changed_files = (synthesis_item or {}).get("changed_files", {})
        members.append(
            {
                "key": key,
                "type": str(
                    item.get("type") or (subtask.member_type if subtask is not None else "") or ""
                ),
                "member_sha256": item.get("member_sha256")
                or item.get("sha256")
                or (subtask.member_sha256 if subtask is not None else None),
                "subtask": (
                    {
                        "status": subtask.status,
                        "attempts": subtask.attempts,
                        "last_error": subtask.last_error,
                        "updated_at": subtask.updated_at,
                    }
                    if subtask is not None
                    else None
                ),
                "analysis": (
                    {
                        "status": analysis_item.get("status"),
                        "records": len(records) if isinstance(records, list) else 0,
                        "rejected": len(rejected) if isinstance(rejected, list) else 0,
                    }
                    if analysis_item is not None
                    else None
                ),
                "synthesis": (
                    {
                        "status": synthesis_item.get("status"),
                        "patches": len(synthesis_item.get("applied") or []),
                        "changed_files": (
                            len(changed_files) if isinstance(changed_files, dict) else 0
                        ),
                    }
                    if synthesis_item is not None
                    else None
                ),
            }
        )
    return members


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

    def _store(self) -> TaskStore:
        return TaskStore(self.config.root / "evolution.db")

    def _save_request(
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
        """把执行参数写进公共上下文；任务开始后上下文只读。"""
        payload_selections = list(selections or [])
        sources = list(dict.fromkeys(str(item["source_db"]) for item in payload_selections)) or [
            str(source)
        ]
        request = {
            "source_db": str(source),
            "sources": sources,
            "ability_root": str(package_root),
            "model_endpoint": model_endpoint or self.config.default_model,
            "session_ids": list(session_ids or ()),
            "selections": payload_selections,
            "mode": mode or self.config.mode,
        }
        with self._store() as store:
            context_record = store.get_context(task_id)
            context = dict(context_record.context)
            context["request"] = request
            store.update_context(task_id, context)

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
        self._save_request(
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
        self._save_request(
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
        if not (self.config.root / "evolution.db").is_file():
            return []
        items: list[dict[str, Any]] = []
        with self._store() as store:
            tasks = store.list_tasks()
        for task in tasks:
            try:
                items.append(self.get(task.task_id))
            except TaskNotFoundError, ValueError, OSError:
                continue
        items.sort(key=lambda item: str(item.get("created_at", "")), reverse=True)
        return items

    def get(self, task_id: str) -> dict[str, Any]:
        with self._store() as store:
            bundle = store.get_task_bundle(task_id)
        task = bundle.task
        context = bundle.context.context
        states = {item.stage: item.payload for item in bundle.states}
        ingest = states.get("ingest") or {}
        analysis = states.get("analysis")
        synthesis = states.get("synthesis")
        aggregate = states.get("aggregate")
        evaluation = states.get("evaluation")
        adoption = (evaluation or {}).get("adoption") if isinstance(evaluation, dict) else None
        goal_report = ingest.get("goal_report") if isinstance(ingest, dict) else {}
        goal_records: list[dict[str, Any]] = []
        for item in (goal_report or {}).get("records", []):
            if not isinstance(item, dict):
                continue
            decision = item.get("decision") if isinstance(item.get("decision"), dict) else {}
            goal_records.append(
                {
                    "traj_id": item.get("traj_id"),
                    "relevant": decision.get("relevant"),
                    "filter_status": item.get("filter_status"),
                    "task_type": decision.get("task_type"),
                    "confidence": decision.get("confidence"),
                    "main_goal": decision.get("main_goal"),
                    "rationale": decision.get("rationale"),
                }
            )
        mode = str((context.get("request") or {}).get("mode") or self.config.mode)
        decision = (evaluation or {}).get("decision") if isinstance(evaluation, dict) else None
        try:
            report = build_report_from_states(
                task_id,
                context=context,
                ingest=ingest,
                analysis=analysis,
                synthesis=synthesis,
                aggregate=aggregate,
                evaluation=evaluation,
                adoption=adoption,
                mode=mode,
                status=task.status,
                decision=decision,
                error=task.error_detail,
            )
        except ValueError, TypeError:
            report = None
        job = self._jobs.get(task_id)
        run_result = None
        if task.status in {"done", "rejected", "failed"}:
            run_result = {
                "mode": mode,
                "status": task.status,
                "decision": decision,
                "finished_at": task.finished_at,
            }
        run_error = None
        if task.status == "failed":
            run_error = {
                "error": task.error_code,
                "message": task.error_detail,
            }
        return {
            "task_id": task.task_id,
            "status": task.status,
            "error_code": task.error_code,
            "ability": context.get("ability", {}),
            "created_at": task.created_at,
            "started_at": task.started_at,
            "result_version": task.result_version,
            "pool": context.get("pool", {}),
            "goal_report": goal_report,
            "goal_records": goal_records,
            "participation": ingest.get("participation", {}) if isinstance(ingest, dict) else {},
            "eval_split": ingest.get("eval_split", {}) if isinstance(ingest, dict) else {},
            "outcome_count": len(ingest.get("label_records", []))
            if isinstance(ingest, dict)
            else 0,
            "subtasks": [
                {
                    "member_key": item.member_key,
                    "member_type": item.member_type,
                    "status": item.status,
                    "attempts": item.attempts,
                    "last_error": item.last_error,
                }
                for item in bundle.subtasks
            ],
            "job": "running" if job is not None and not job.done() else "idle",
            "run_result": run_result,
            "report": report,
            "run_error": run_error,
            "run_cancelled": (
                {"cancelled": True, "at": task.finished_at}
                if task.error_code == "cancelled"
                else None
            ),
            "adoption": adoption,
            "candidate": aggregate is not None and aggregate.get("status") == "ready",
            "candidate_files": [],
            "artifacts": [],
            "evaluation": evaluation,
            "decision": decision,
        }

    def get_view(self, task_id: str) -> dict[str, Any]:
        """一次返回任务详情页所需的全部数据（含五阶段原始 payload）。"""
        with self._store() as store:
            bundle = store.get_task_view_bundle(task_id)
        task = bundle.task
        context_record = bundle.context
        context = context_record.context
        stages = {item.stage: item for item in bundle.states}
        payloads = {name: item.payload for name, item in stages.items()}
        ingest = payloads.get("ingest") or {}
        analysis = payloads.get("analysis")
        synthesis = payloads.get("synthesis")
        aggregate = payloads.get("aggregate")
        evaluation = payloads.get("evaluation")
        adoption = (evaluation or {}).get("adoption") if isinstance(evaluation, dict) else None
        decision = (evaluation or {}).get("decision") if isinstance(evaluation, dict) else None
        mode = str((context.get("request") or {}).get("mode") or self.config.mode)
        stable_at = (
            task.finished_at
            or max((item.updated_at for item in bundle.states), default=None)
            or task.created_at
        )
        try:
            report = build_report_from_states(
                task_id,
                context=context,
                ingest=ingest,
                analysis=analysis,
                synthesis=synthesis,
                aggregate=aggregate,
                evaluation=evaluation,
                adoption=adoption,
                mode=mode,
                status=task.status,
                decision=decision,
                error=task.error_detail,
                generated_at=stable_at,
            )
        except ValueError, TypeError:
            report = None

        stage_bytes = {name: item.payload_bytes for name, item in stages.items()}
        stage_total = sum(stage_bytes.values())
        job = self._jobs.get(task_id)
        running = job is not None and not job.done()

        digest = hashlib.sha256()
        digest.update(b"evolution.task-view/1")
        digest.update(f"{task.revision}".encode())
        digest.update(
            f"{context_record.schema_version}:{context_record.revision}:"
            f"{context_record.context_sha256}".encode()
        )
        for name in _STAGE_ORDER:
            item = stages.get(name)
            if item is None:
                continue
            digest.update(f"{name}:{item.revision}:{item.status}:{item.payload_sha256}".encode())
        etag = f'"sha256:{digest.hexdigest()}"'

        return {
            "schema_version": "evolution.task-view/1",
            "task": {
                "task_id": task.task_id,
                "status": task.status,
                "created_at": task.created_at,
                "started_at": task.started_at,
                "finished_at": task.finished_at,
                "duration_ms": _duration_ms(task.started_at, task.finished_at),
                "running_since": task.running_since,
                "result_version": task.result_version,
                "error_code": task.error_code,
                "error_detail": task.error_detail,
                "revision": task.revision,
            },
            "context": context,
            "context_meta": {
                "schema_version": context_record.schema_version,
                "revision": context_record.revision,
                "sha256": context_record.context_sha256,
                "bytes": context_record.context_bytes,
                "created_at": context_record.created_at,
                "updated_at": context_record.updated_at,
            },
            "members": _build_members(context, bundle.subtasks, analysis, synthesis),
            "subtasks": [
                {
                    "member_key": item.member_key,
                    "member_type": item.member_type,
                    "member_sha256": item.member_sha256,
                    "status": item.status,
                    "attempts": item.attempts,
                    "last_error": item.last_error,
                    "updated_at": item.updated_at,
                }
                for item in bundle.subtasks
            ],
            "stages": {
                name: {
                    "stage": name,
                    "status": item.status,
                    "revision": item.revision,
                    "schema_version": item.schema_version,
                    "payload_sha256": item.payload_sha256,
                    "created_at": item.created_at,
                    "updated_at": item.updated_at,
                    "payload_bytes": item.payload_bytes,
                    "payload": item.payload,
                }
                for name, item in stages.items()
            },
            "stage_order": list(_STAGE_ORDER),
            "report": report,
            "storage": {
                "measure": "UTF-8 JSON bytes; excludes SQLite page overhead",
                "rows": {
                    "tasks": 1,
                    "task_context": 1,
                    "subtasks": len(bundle.subtasks),
                    "task_state": len(bundle.states),
                },
                "bytes": {
                    "context": context_record.context_bytes,
                    "stages": stage_bytes,
                    "stage_total": stage_total,
                    "context_plus_stages": context_record.context_bytes + stage_total,
                },
            },
            "capabilities": {
                "start": task.status in {"created", "queued"} and not running,
                "retry": task.status == "failed",
                "cancel": task.status in _ACTIVE_STATUSES,
                "adopt": decision == "adopt" and adoption is None,
                "rollback": bool(task.result_version),
                "refresh": True,
                "download_artifacts": False,
            },
            "etag": etag,
        }

    def list_task_summaries(
        self,
        *,
        limit: int = 50,
        cursor: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """任务列表摘要 + cursor 分页；不加载阶段 payload。"""
        if not (self.config.root / "evolution.db").is_file():
            return {"items": [], "next_cursor": None}
        decoded = _decode_cursor(cursor) if cursor else None
        limit = max(1, min(limit, 200))
        with self._store() as store:
            rows = store.list_task_summaries(
                limit=limit + 1,
                cursor=decoded,
                status=status,
            )
        has_more = len(rows) > limit
        visible = rows[:limit]
        next_cursor = None
        if has_more and visible:
            last = visible[-1]
            next_cursor = _encode_cursor(str(last["created_at"]), str(last["task_id"]))
        return {
            "items": [
                {
                    "task_id": item["task_id"],
                    "status": item["status"],
                    "created_at": item["created_at"],
                    "started_at": item["started_at"],
                    "finished_at": item["finished_at"],
                    "duration_ms": _duration_ms(item["started_at"], item["finished_at"]),
                    "result_version": item["result_version"],
                    "error_code": item["error_code"],
                    "ability": {
                        "full_name": item["ability_full_name"],
                        "version": item["ability_version"],
                    },
                    "subtask_count": item["subtask_count"],
                    "stage_count": item["stage_count"],
                    "decision": item["decision"],
                    "payload_bytes": item["payload_bytes"],
                }
                for item in visible
            ],
            "next_cursor": next_cursor,
        }

    async def start(self, task_id: str) -> dict[str, Any]:
        logger.info("[evolution:%s] start requested", task_id)
        existing = self._jobs.get(task_id)
        if existing is not None and not existing.done():
            return {"task_id": task_id, "job": "running"}
        with self._store() as store:
            task = store.get_task(task_id)
            if task.status == "created":
                if not store.enqueue_task(task_id):
                    task = store.get_task(task_id)
            elif task.status != "queued":
                return {
                    "task_id": task_id,
                    "job": "not_pending",
                    "status": task.status,
                }
        if not self.claim_task(task_id):
            with self._store() as store:
                status = store.get_task(task_id).status
            if status in _ACTIVE_STATUSES:
                return {"task_id": task_id, "job": "queued", "status": status}
            return {"task_id": task_id, "job": "not_pending", "status": status}
        asyncio.create_task(self.execute_claim(task_id))
        logger.info("[evolution:%s] queued for execution", task_id)
        return {"task_id": task_id, "job": "queued"}

    async def retry(self, task_id: str) -> dict[str, Any]:
        """原地重置 failed 任务并重新启动。"""
        logger.info("[evolution:%s] retry requested", task_id)
        existing = self._jobs.get(task_id)
        if existing is not None and not existing.done():
            return {"task_id": task_id, "job": "running"}
        with self._store() as store:
            task = store.get_task(task_id)
            if task.status != "failed":
                return {"task_id": task_id, "job": "not_pending", "status": task.status}
            if not store.reset_failed_task(task_id):
                return {"task_id": task_id, "job": "not_pending"}
            store.delete_states(task_id)
        logger.info("[evolution:%s] retry reset complete", task_id)
        return await self.start(task_id)

    def claim_task(self, task_id: str) -> bool:
        """把 queued 任务原子地置为 ingesting；worker 与启动接口共用。"""
        try:
            with self._store() as store:
                return store.claim_task(task_id, started_at=_now())
        except TaskNotFoundError, ValueError, OSError:
            return False

    def claim_next(self) -> str | None:
        """扫描任务库，返回并领取一个待执行任务。"""
        if not (self.config.root / "evolution.db").is_file():
            return None
        with self._store() as store:
            queued = store.list_tasks(status="queued")
        for task in queued:
            if task.task_id in self._jobs and not self._jobs[task.task_id].done():
                continue
            if self.claim_task(task.task_id):
                return task.task_id
        return None

    def recover_orphans(self) -> int:
        """把上次进程留下的中间状态任务重新放回 queued。"""
        if not (self.config.root / "evolution.db").is_file():
            return 0
        recovered = 0
        with self._store() as store:
            for task in store.list_tasks():
                if task.status not in _ACTIVE_STATUSES:
                    continue
                store.update_task(
                    task.task_id,
                    status="queued",
                    started_at=None,
                    finished_at=None,
                    running_since=None,
                    error_code="worker_restarted",
                )
                recovered += 1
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
        """返回评测阶段已记录的安装事实；安装本身由评测阶段自动完成。"""
        with self._store() as store:
            task = store.get_task(task_id)
            evaluation = store.get_state(task_id, "evaluation")
        adoption = (
            evaluation.payload.get("adoption") if isinstance(evaluation.payload, dict) else None
        )
        if isinstance(adoption, dict) and adoption:
            return {"task_id": task_id, **adoption}
        if task.result_version:
            return {
                "task_id": task_id,
                "version": task.result_version,
                "already_installed": True,
            }
        raise TaskStateError("评测阶段未自动安装，任务没有可采纳的候选包")

    async def rollback(self, task_id: str) -> dict[str, Any]:
        if self.config.install_root is None:
            raise ValueError("未配置 install_root，无法回退")
        return await asyncio.to_thread(
            rollback_task,
            task_id,
            root=self.config.root,
            install_root=self.config.install_root,
        )

    async def cancel(self, task_id: str) -> dict[str, Any]:
        event = self._cancel_events.get(task_id)
        job = self._jobs.get(task_id)
        if event is None or job is None or job.done():
            return {"task_id": task_id, "cancelled": False, "reason": "not_running"}
        event.set()
        return {"task_id": task_id, "cancelled": True}

    def _run_sync(self, task_id: str) -> None:
        with self._store() as store:
            context = store.get_context(task_id).context
        request = context.get("request") or {}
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
            result = run_task_end_to_end(
                task_id,
                root=self.config.root,
                goal_judge=P0Judge(completion, model=chat_format.model),
                member_judge=ModelMemberJudge(completion, model=chat_format.model),
                patch_judge=ModelPatchJudge(completion, model=chat_format.model),
                label_judge=ModelLabelJudge(completion, model=chat_format.model),
                cluster_judge=ModelClusterJudge(completion, model=chat_format.model),
                patch_reducer=ModelPatchReducer(completion, model=chat_format.model),
                should_cancel=cancel_event.is_set,
                install_root=self.config.install_root,
                auto_adopt=True,
                mode=mode,
            )
            logger.info(
                "[evolution:%s] run finished status=%s decision=%s",
                task_id,
                result.get("status"),
                result.get("decision"),
            )
        except Exception as exc:  # noqa: BLE001 - 后台任务必须留痕
            logger.exception("[evolution:%s] run failed: %s", task_id, exc)
            cancelled = cancel_event.is_set()
            try:
                with self._store() as store:
                    store.update_task(
                        task_id,
                        status="rejected" if cancelled else "failed",
                        finished_at=_now(),
                        error_code="cancelled" if cancelled else "run_error",
                        error_detail=(
                            "任务已取消" if cancelled else f"{type(exc).__name__}: {exc}"
                        ),
                    )
            except EvolutionError:
                pass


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
