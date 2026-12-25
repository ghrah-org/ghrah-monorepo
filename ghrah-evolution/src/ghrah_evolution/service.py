# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 管理面服务。

把 ``ghrah_evolution.core`` 的任务能力包装成 Web 可用的创建/启动/查询接口。
任务事实统一落在 ``<root>/evolution.db``：``tasks`` 负责任务管理，``task_context``
保存公共输入，``task_state`` 保存五个阶段的中间产物。服务层不再读写任务目录。

配置/时间游标工具在 ``service_config``，能力包解析在 ``service_ability``，
详情/视图组装在 ``service_views``；本模块按原名重新导出这些符号，保持原有
导入路径与 monkeypatch 接缝不变。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path
from typing import Any

from ghrah_evolution.catalog import EvolutionCatalog, SqliteProjectDirectory
from ghrah_evolution.core import (
    ChatFormatCompletion,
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
from ghrah_evolution.core.domain.errors import EvolutionError, TaskStateError
from ghrah_evolution.core.tasks.report import build_report_from_states
from ghrah_evolution.interface import TrajectoryInterface
from ghrah_evolution.service_ability import (
    _ability_base,
    _check_report,
)
from ghrah_evolution.service_ability import (
    _file_digest as _file_digest,
)
from ghrah_evolution.service_ability import (
    _resolve_member_path as _resolve_member_path,
)
from ghrah_evolution.service_ability import (
    _tree_digest as _tree_digest,
)
from ghrah_evolution.service_config import _DEFAULT_MODEL as _DEFAULT_MODEL
from ghrah_evolution.service_config import (
    _STAGE_ORDER,
    EvolutionConfig,
    _decode_cursor,
    _duration_ms,
    _encode_cursor,
    _ensure_within,
    _now,
    _safe_task_id,
)
from ghrah_evolution.service_views import (
    _build_members,
    build_summary_page,
    build_task_detail,
    build_task_view,
)

__all__ = ["EvolutionConfig", "EvolutionService"]

logger = logging.getLogger(__name__)

_ACTIVE_STATUSES = frozenset({"ingesting", "analyzing", "running", "aggregating", "evaluating"})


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
        self._trajectory_cache: tuple[str, float, list[dict[str, Any]]] | None = None
        if project_store is None and project_store_provider is None:
            default_db = (
                config.subject_db or Path.home() / ".ghrah" / "workbench" / "data" / "subject.db"
            )
            project_store = SqliteProjectDirectory(default_db)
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
        interface_url: str | None = None,
    ) -> dict[str, Any]:
        base = interface_url or self.config.interface_url
        selection_ids = tuple(dict.fromkeys(session_ids or []))
        selection_pairs = tuple(
            (str(item["project_id"]), str(item["session_id"])) for item in (selections or [])
        )
        trajectories = await self.catalog.resolve_trajectories(
            selection_ids,
            selections=selection_pairs,
            interface=TrajectoryInterface(base) if base else None,
            snapshot_root=self.config.root,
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
        interface_url: str | None = None,
    ) -> list[dict[str, Any]]:
        base = interface_url or self.config.interface_url
        now = time.monotonic()
        cache = self._trajectory_cache
        if cache is None or cache[0] != base or now - cache[1] > 10:
            items = await self.catalog.list_trajectories(
                interface=TrajectoryInterface(base) if base else None
            )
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
            self._trajectory_cache = (base, now, payload)
        payload = self._trajectory_cache[2]
        start = max(0, offset)
        return payload[start : start + max(1, min(limit, 500))]

    async def list_abilities(self) -> list[dict[str, Any]]:
        return self.catalog.list_abilities()

    def list_models(self) -> list[dict[str, Any]]:
        """返回 Agentconf 中可执行的 Chat Completions 端点；库不可读时退回静态配置。"""
        from ghrah_evolution.model_endpoints import EndpointResolutionError, list_chat_endpoints

        try:
            items = list_chat_endpoints(self.config.agentconf_db)
        except EndpointResolutionError:
            logger.exception("读取 Agentconf 端点目录失败，退回静态模型配置")
            items = []
        if items:
            return [
                {
                    "name": item["name"],
                    "model_name": item["model_name"],
                    "api_format": item["api_format"],
                }
                for item in items
            ]
        if not self.config.model_chat_completions_url or not self.config.model_name:
            return []
        return [
            {
                "name": self.config.model_name,
                "model_name": self.config.model_name,
                "api_format": "openai.chat_completions",
            }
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
        job = self._jobs.get(task_id)
        return build_task_detail(
            bundle,
            mode_default=self.config.mode,
            job_running=job is not None and not job.done(),
            report_builder=build_report_from_states,
        )

    def get_view(self, task_id: str) -> dict[str, Any]:
        """一次返回任务详情页所需的全部数据（含五阶段原始 payload）。"""
        with self._store() as store:
            bundle = store.get_task_view_bundle(task_id)
        job = self._jobs.get(task_id)
        return build_task_view(
            bundle,
            mode_default=self.config.mode,
            job_running=job is not None and not job.done(),
            report_builder=build_report_from_states,
            members_builder=_build_members,
            stage_order=_STAGE_ORDER,
            active_statuses=_ACTIVE_STATUSES,
            duration_ms=_duration_ms,
        )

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
        return build_summary_page(
            rows,
            limit=limit,
            encode_cursor=_encode_cursor,
            duration_ms=_duration_ms,
        )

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

    def _chat_target(self, endpoint: str) -> tuple[str, str, str | None]:
        """把任务所选端点名解析为可直接提交的完整地址、模型名与密钥。"""
        from ghrah_evolution.model_endpoints import EndpointResolutionError, resolve_chat_endpoint

        if not endpoint:
            raise EvolutionError("未选择模型端点，无法执行演化推理")
        try:
            resolved = resolve_chat_endpoint(self.config.agentconf_db, endpoint)
        except EndpointResolutionError as exc:
            static = self.config.model_chat_completions_url
            if static and self.config.model_name == endpoint:
                return static, endpoint, None
            raise EvolutionError(str(exc)) from exc
        return resolved.url, resolved.model, resolved.api_key

    def _default_endpoint(self) -> str:
        """未显式选择时取 Agentconf 中第一个可执行端点。"""
        items = self.list_models()
        if items:
            return str(items[0]["name"])
        return str(self.config.model_name or "")

    def _run_sync(self, task_id: str) -> None:
        with self._store() as store:
            context = store.get_context(task_id).context
        request = context.get("request") or {}
        endpoint = str(request.get("model_endpoint") or "").strip()
        mode = str(request.get("mode") or self.config.mode)
        cancel_event = self._cancel_events.get(task_id) or threading.Event()
        try:
            url, model, api_key = self._chat_target(endpoint or self._default_endpoint())
            logger.info(
                "[evolution:%s] run start mode=%s endpoint=%s model=%s",
                task_id,
                mode,
                endpoint or model,
                model,
            )
            from ghrah_evolution.core.prompts.gateway import GatewayChatFormat

            chat_format = GatewayChatFormat(
                self.config.gateway_db or (self.config.root / "gateway.sqlite3"),
                url=url,
                model=model,
                api_key=api_key,
                api_key_env=self.config.model_api_key_env,
            )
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
