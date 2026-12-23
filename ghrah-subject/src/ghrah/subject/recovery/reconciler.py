# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""ReconciliationService：Subject 全栈 reconcile。

在装配层末尾触发（assemble_subject，所有 unit ACTIVE 后）：加载 desired-state →
对每个 desired project 校验 workspace/cluster/agent/实例 manifest 一致性 →
首次启动 bootstrap default project（建立 default cluster + default workspace + 迁移
sentinel task + 归入现有 agent）→ 发送 ``subject_reconciled``/``reconcile_failed``
事件。

依赖经构造注入，不直接 import service_keys，便于独立单测
（mock Protocol）。全程 try/except：失败仅发 ``reconcile_failed`` + log，不会崩溃退出
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ghrah.protocol.payloads.project import RecoveryProgressPayload
from ghrah.protocol.types import EventType, ProjectStatus, RecoveryAction

from ghrah.subject.config import RecoveryConfig
from ghrah.subject.recovery.desired_state import (
    DesiredStateRecord,
    DesiredStateStore,
)

if TYPE_CHECKING:
    from ghrah.subject.project.models import AgentRecord, ProjectRecord
    from ghrah.subject.runtime.service_keys import (
        CoreClusterRegistryService as ClusterRegistryProtocol,
    )
    from ghrah.subject.runtime.service_keys import (
        ProjectManagerService,
    )
    from ghrah.subject.sandbox.workspace import WorkspaceManager
    from ghrah.subject.task.store import TaskStore

logger = logging.getLogger(__name__)

__all__ = ["ReconcileReport", "ReconciliationService"]

OnEvent = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass
class ReconcileReport:
    """reconcile 结果摘要（内部富类型，发事件时映射为 ReconcileReportPayload）。"""

    subject_id: str
    success: bool = True
    bootstrap: bool = False
    projects_reconciled: int = 0
    agents_spawned: int = 0
    agents_restored: int = 0
    agents_initialized: int = 0
    agents_failed: int = 0
    agent_results: list[dict[str, str]] = field(default_factory=list)
    workspaces_adopted: int = 0
    tasks_migrated: int = 0
    paused: int = 0
    dropped: int = 0
    errors: list[str] = field(default_factory=list)

    def to_payload(self) -> dict[str, Any]:
        """映射为 protocol ``ReconcileReportPayload`` 形态 dict。"""
        return {
            "subject_id": self.subject_id,
            "success": self.success,
            "projects_reconciled": self.projects_reconciled,
            "agents_spawned": self.agents_spawned,
            "agents_restored": self.agents_restored,
            "agents_initialized": self.agents_initialized,
            "agents_failed": self.agents_failed,
            "agent_results": list(self.agent_results),
            "workspaces_adopted": self.workspaces_adopted,
            "errors": list(self.errors),
            "bootstrap": self.bootstrap,
            "paused": self.paused,
            "dropped": self.dropped,
            "tasks_migrated": self.tasks_migrated,
        }


class ReconciliationService:
    """Subject 全栈 reconcile 服务。

    Args:
        desired_store: DesiredStateStore（ProjectStore 的可重建派生缓存）。
        project_mgr: ProjectManagerService（提供 bootstrap_default_project /
            adopt_existing_agents + 13 命令；reconcile 首启经其 bootstrap）。
        workspace_mgr: WorkspaceManager（列已登记 workspace + 注册/重建 default ws）。
        task_store: TaskStore（reassign_project_id 迁移 sentinel task）。
        cluster_registry: CoreClusterRegistryService（ensure_cluster + get_handle）。
        subject_id: 对账归属 subject 标识。
        on_event: 事件回调（unit 注入，转 internal event_bus）。
        config: RecoveryConfig（on_unknown_workspace / bootstrap_default_project）。
    """

    def __init__(
        self,
        desired_store: DesiredStateStore,
        project_mgr: ProjectManagerService,
        workspace_mgr: WorkspaceManager,
        task_store: TaskStore,
        cluster_registry: ClusterRegistryProtocol,
        *,
        subject_id: str,
        on_event: OnEvent | None = None,
        config: RecoveryConfig,
    ) -> None:
        self._desired_store = desired_store
        self._project_mgr = project_mgr
        self._workspace_mgr = workspace_mgr
        self._task_store = task_store
        self._cluster_transport = cluster_registry
        self._subject_id = subject_id
        self._on_event = on_event
        self._config = config
        self._last_report: ReconcileReport | None = None
        self._recovery_locks: dict[str, asyncio.Lock] = {}

    async def reconcile(self) -> ReconcileReport:
        """执行全栈 reconcile。幂等可重复。不 raise。"""
        report = ReconcileReport(subject_id=self._subject_id)
        try:
            await self._desired_store.start()
            projects = await self._load_projects()
            needs_bootstrap = not projects and self._config.bootstrap_default_project
            if needs_bootstrap:
                await self._bootstrap(report)
                projects = await self._load_projects()
            # ProjectStore 是权威；每次启动都由其刷新 desired cache，绝不反向覆盖。
            await self._desired_store.save(
                DesiredStateRecord(subject_id=self._subject_id, projects=projects)
            )
            await self._reconcile_projects(projects, report)
        except Exception as exc:  # noqa: BLE001 — 不阻断启动
            logger.exception("reconcile failed")
            report.success = False
            report.errors.append(f"reconcile error: {exc}")
        report.success = report.success and not report.errors
        await self._emit(report)
        self._last_report = report
        return report

    async def reconcile_light(self) -> ReconcileReport:
        """启动轻量对账：只刷新 desired-state / 首启 bootstrap，不拉起任何 Agent。

        历史项目里的 desired-running Agent 留待打开或切换项目时经
        :meth:`reconcile_project` 按需恢复。
        """
        report = ReconcileReport(subject_id=self._subject_id)
        try:
            await self._desired_store.start()
            projects = await self._load_projects()
            needs_bootstrap = not projects and self._config.bootstrap_default_project
            if needs_bootstrap:
                await self._bootstrap(report)
                projects = await self._load_projects()
            await self._desired_store.save(
                DesiredStateRecord(subject_id=self._subject_id, projects=projects)
            )
            report.projects_reconciled = len(projects)
        except Exception as exc:  # noqa: BLE001 — 不阻断启动
            logger.exception("light reconcile failed")
            report.success = False
            report.errors.append(f"reconcile error: {exc}")
        report.success = report.success and not report.errors
        await self._emit(report)
        self._last_report = report
        return report

    async def reconcile_project(self, project_id: str) -> ReconcileReport:
        """只恢复一个项目的 desired-running Agent（打开 / 切换项目时调用）。"""
        report = ReconcileReport(subject_id=self._subject_id)
        if not self._config.enabled:
            return report
        try:
            result = await self._project_mgr.handle_command(
                "project_get", {"project_id": project_id}
            )
            if not result.get("success"):
                report.success = False
                report.errors.append(result.get("error") or "project_get failed")
                return report
            raw = (result.get("data") or {}).get("project")
            from ghrah.subject.project.models import ProjectRecord

            project = ProjectRecord.model_validate(raw)
            if project.archived_at is not None:
                return report
            await self._reconcile_project(project, report)
        except Exception as exc:  # noqa: BLE001 — 按需恢复失败不推翻记录
            logger.exception("reconcile project %s failed", project_id)
            report.success = False
            report.errors.append(f"project {project_id}: {exc}")
        report.success = report.success and not report.errors
        return report

    async def _reconcile_projects(
        self, projects: list[ProjectRecord], report: ReconcileReport
    ) -> None:
        """按最近活跃优先、有限并发地对账各项目，结果确定性地合并回主报告。"""
        concurrency = max(1, self._config.reconcile_concurrency)
        semaphore = asyncio.Semaphore(concurrency)
        ordered = sorted(projects, key=_activity_key, reverse=True)

        async def one(project: ProjectRecord) -> ReconcileReport:
            async with semaphore:
                local = ReconcileReport(subject_id=self._subject_id)
                try:
                    await self._reconcile_project(project, local)
                except Exception as exc:  # noqa: BLE001 — 单个项目失败不阻断其他项目
                    logger.exception("reconcile project %s failed", project.project_id)
                    local.success = False
                    local.errors.append(f"project {project.project_id}: {exc}")
                return local

        results = await asyncio.gather(*(one(project) for project in ordered))
        for local in results:
            _merge_report(report, local)

    def _agent_key(self, agent: AgentRecord) -> str:
        return agent.agent_id or agent.name

    def _mark_pending(self, project: ProjectRecord) -> bool:
        """把该项目中将被恢复的 Agent 标成「恢复中」（供前端显示启动中）。"""
        if (
            project.status != ProjectStatus.ACTIVE
            or project.recovery.on_restart != RecoveryAction.RESUME
        ):
            return False
        keys = [
            self._agent_key(agent) for agent in project.agents if agent.desired_state == "running"
        ]
        if keys:
            self._project_mgr.mark_recovery_pending(project.project_id, keys)
        return bool(keys)

    async def _publish_progress(self, project: ProjectRecord) -> None:
        """从项目管理器的当前标记重建进度，观察端丢失事件时可通过列表重读。"""
        if self._on_event is None:
            return
        payload = RecoveryProgressPayload(
            project_id=project.project_id,
            pending_agent_ids=[
                agent.agent_id
                for agent in project.agents
                if agent.agent_id
                and self._project_mgr.is_recovery_pending(project.project_id, agent.agent_id)
            ],
        )
        try:
            await self._on_event(EventType.RECOVERY_PROGRESS.value, payload.model_dump(mode="json"))
        except Exception:
            logger.exception("reconcile: progress notification failed")

    async def reconcile_status(self) -> ReconcileReport | None:
        """返回最近一次 reconcile 报告（供 reconcile_status 命令）。"""
        return self._last_report

    async def _load_projects(self) -> list[ProjectRecord]:
        """从 ProjectManager/ProjectStore 读取恢复权威状态。"""
        result = await self._project_mgr.handle_command("project_list", {"include_deleted": False})
        if not result.get("success"):
            raise RuntimeError(result.get("error") or "project_list failed")
        from ghrah.subject.project.models import ProjectRecord

        raw_projects = (result.get("data") or {}).get("projects", [])
        return [ProjectRecord.model_validate(project) for project in raw_projects]

    # ─── bootstrap（首启） ───

    async def _bootstrap(self, report: ReconcileReport) -> None:
        """首启 bootstrap：建 default project + 迁移 sentinel task + 归入现有 agent。

        前置：desired-state 为空 且 无已登记 workspace（WorkspaceManager.list_records 空）。
        """
        if self._workspace_mgr.list_records():
            logger.info("reconcile: workspace(s) already registered, skip bootstrap")
            return
        logger.info("reconcile: first-start bootstrap default project")
        project = await self._project_mgr.bootstrap_default_project()
        report.bootstrap = True
        report.projects_reconciled += 1
        if project.project_id:
            agents = await self._project_mgr.adopt_existing_agents(project.project_id)
            report.agents_spawned += len(agents)
        migrated = await self._task_store.reassign_project_id(
            "", project.project_id, include_terminal=True, include_deleted=True
        )
        report.tasks_migrated = migrated
        await self._save_desired()

    async def _save_desired(self) -> None:
        """从 ProjectStore 经 project_mgr 拉全量 projects 保存 desired-state。

        ``project_mgr.handle_command("project_list", {})`` 返回 list 结果；
        为避免依赖 ProjectStore 直连，经 project_mgr 命令取。此处用 list 命令。
        """
        result = await self._project_mgr.handle_command("project_list", {"include_deleted": False})
        projects_data = result.get("data", {}).get("projects", []) if result.get("success") else []
        from ghrah.subject.project.models import ProjectRecord

        projects = [ProjectRecord.model_validate(p) for p in projects_data]
        await self._desired_store.save(
            DesiredStateRecord(subject_id=self._subject_id, projects=projects)
        )

    # ─── 单 project reconcile ───

    async def _reconcile_project(self, project: ProjectRecord, report: ReconcileReport) -> None:
        """对账单个 project：workspace / cluster / 实例 manifest / agent。"""
        report.projects_reconciled += 1
        if project.status != ProjectStatus.ACTIVE:
            report.paused += len(project.agents)
            return
        # 多个观察端同时打开同一项目时，不能清掉另一轮尚未完成的进度。
        async with self._recovery_locks.setdefault(project.project_id, asyncio.Lock()):
            pending = self._mark_pending(project)
            try:
                if pending:
                    await self._publish_progress(project)
                await self._restore_project(project, report)
            finally:
                if pending:
                    self._project_mgr.clear_recovery_pending(project.project_id)
                    await self._publish_progress(project)

    async def _restore_project(self, project: ProjectRecord, report: ReconcileReport) -> None:
        # workspace：经 WorkspaceManager 已登记记录比对（不重复扫描，复用 orphan adopt）
        registered_ids = {r.workspace_id for r in self._workspace_mgr.list_records()}
        for mount in project.workspaces:
            if mount.workspace_id in registered_ids:
                continue
            await self._handle_unknown_workspace(project, mount, report)
        # 单元：幂等 init（单元按项目唯一）
        for cluster_id in (project.project_id,):
            try:
                await self._cluster_transport.ensure_cluster(
                    cluster_id,
                    project_id=project.project_id,
                    project_root_locator=project.project_root_locator,
                )
            except Exception as exc:  # noqa: BLE001
                report.errors.append(
                    f"project {project.project_id}: ensure_cluster({cluster_id}) failed: {exc}"
                )
        # agent：spawn 缺失的（recovery=resume）
        if project.recovery.on_restart != RecoveryAction.RESUME:
            if project.recovery.on_restart == RecoveryAction.PAUSE:
                report.paused += len(project.agents)
            elif project.recovery.on_restart == RecoveryAction.DROP:
                report.dropped += len(project.agents)
            return
        await self._reconcile_agents(project, report)

    async def _handle_unknown_workspace(
        self,
        project: ProjectRecord,
        mount: Any,
        report: ReconcileReport,
    ) -> None:
        """desired 存在但 workspace 未登记：按 config.on_unknown_workspace 处理。

        RESUME：经 WorkspaceManager.register_workspace 重建（需 locator，MVP
            仅记录错误，locator 未在 desired-state 持久化，记 TODO）。
        PAUSE：report.paused++。
        DROP：report.dropped++。
        """
        action = self._config.on_unknown_workspace
        if action == RecoveryAction.PAUSE:
            report.paused += 1
            logger.warning(
                "reconcile: workspace %s (project %s) not registered, paused",
                getattr(mount, "workspace_id", "?"),
                project.project_id,
            )
        elif action == RecoveryAction.DROP:
            report.dropped += 1
            logger.warning(
                "reconcile: workspace %s (project %s) not registered, dropped",
                getattr(mount, "workspace_id", "?"),
                project.project_id,
            )
        else:  # RESUME
            # MVP: locator 未持久化于 desired-state，无法 register；记 TODO
            report.errors.append(
                f"project {project.project_id}: workspace "
                f"{getattr(mount, 'workspace_id', '?')} not registered; "
                "RESUME rebuild requires locator (TODO manifest-instance)"
            )

    async def _reconcile_agents(self, project: ProjectRecord, report: ReconcileReport) -> None:
        """对账 agent：校验实例 manifest（os.path.exists）+ spawn 缺失 agent。"""
        names = Counter(agent.name for agent in project.agents)
        cluster_id = project.project_id
        try:
            handle = self._cluster_transport.get_handle(cluster_id)
        except KeyError:
            try:
                handle = await self._cluster_transport.ensure_cluster(
                    cluster_id,
                    project_id=project.project_id,
                    project_root_locator=project.project_root_locator,
                )
            except Exception as exc:  # noqa: BLE001
                report.errors.append(
                    f"project {project.project_id}: ensure_cluster({cluster_id}) "
                    f"for agents failed: {exc}"
                )
                return
        try:
            existing_agents = await handle.list_agents(project.project_id)
            existing_ids = {str(a.get("agent_id")) for a in existing_agents if a.get("agent_id")}
            existing_names = {a.get("name") for a in existing_agents}
        except Exception as exc:  # noqa: BLE001
            report.errors.append(
                f"project {project.project_id}: list_agents({cluster_id}) failed: {exc}"
            )
            return
        desired = [agent for agent in project.agents if agent.desired_state == "running"]
        for index, agent in enumerate(desired):
            try:
                await self._reconcile_agent(
                    project,
                    agent,
                    names[agent.name],
                    handle,
                    existing_ids,
                    existing_names,
                    report,
                )
            finally:
                self._project_mgr.clear_recovery_pending(project.project_id, self._agent_key(agent))
                if index + 1 < len(desired):
                    await self._publish_progress(project)

    async def _reconcile_agent(
        self,
        project: ProjectRecord,
        agent: AgentRecord,
        name_count: int,
        handle: Any,
        existing_ids: set[str],
        existing_names: set[Any],
        report: ReconcileReport,
    ) -> None:
        """对账并恢复单个 agent；调用方负责清除其恢复中标记。"""
        if name_count > 1:
            report.agents_failed += 1
            error = "duplicate Agent name after cluster retirement"
            report.errors.append(
                f"project {project.project_id} agent {agent.name} "
                f"({agent.agent_id or 'missing id'}): {error}"
            )
            report.agent_results.append(
                {
                    "project_id": project.project_id,
                    "agent_id": agent.agent_id,
                    "agent_name": agent.name,
                    "outcome": "failed",
                    "error": error,
                }
            )
            return
        # 实例 manifest 校验（当前仅 os.path.exists，缺失 warning 不渲染）。
        # 记录模型已不再携带该字段：有值才校验，别把恢复循环打成异常。
        manifest_path = getattr(agent, "instance_manifest_path", "") or ""
        if manifest_path and not os.path.exists(manifest_path):
            logger.warning(
                "reconcile: instance manifest missing for agent %s "
                "(project %s): %s — TODO manifest-instance render",
                agent.name,
                project.project_id,
                manifest_path,
            )
        if (agent.agent_id and agent.agent_id in existing_ids) or (
            not agent.agent_id and agent.name in existing_names
        ):
            return
        recovery_mode, spawn_error = await self._spawn_agent(project.project_id, agent)
        if recovery_mode == "skipped":
            return
        if recovery_mode is not None:
            report.agents_spawned += 1
            if recovery_mode in {"resumed", "restored"}:
                report.agents_restored += 1
            elif recovery_mode in {"created", "initialized"}:
                report.agents_initialized += 1
            report.agent_results.append(
                {
                    "project_id": project.project_id,
                    "agent_id": agent.agent_id,
                    "agent_name": agent.name,
                    "outcome": recovery_mode,
                }
            )
            return
        report.agents_failed += 1
        message = (
            f"project {project.project_id} cluster {project.project_id} agent "
            f"{agent.agent_id or agent.name}: {spawn_error or 'spawn failed'}"
        )
        report.errors.append(message)
        report.agent_results.append(
            {
                "project_id": project.project_id,
                "agent_id": agent.agent_id,
                "agent_name": agent.name,
                "outcome": "failed",
                "error": spawn_error or "spawn failed",
            }
        )

    async def _spawn_agent(
        self, project_id: str, agent: AgentRecord
    ) -> tuple[str | None, str | None]:
        """spawn 单个 agent；返回 ``(outcome, error)``。"""
        try:
            return await self._project_mgr.restore_agent_if_desired(
                project_id, agent.agent_id, agent.name
            )
        except Exception as exc:
            logger.warning("reconcile: restore %s failed: %s", agent.name, exc)
            return None, str(exc)

    # ─── 事件 ───

    async def _emit(self, report: ReconcileReport) -> None:
        if self._on_event is None:
            return
        event_type = "subject_reconciled" if report.success else "reconcile_failed"
        try:
            await self._on_event(event_type, report.to_payload())
        except Exception:  # noqa: BLE001
            logger.exception("reconcile: emit event failed")


def _activity_key(project: ProjectRecord) -> datetime:
    """最近活跃优先：项目记录最后更新时间越新越靠前。"""
    updated = getattr(project, "updated_at", None)
    if not isinstance(updated, datetime):
        return datetime.min.replace(tzinfo=UTC)
    if updated.tzinfo is None:
        return updated.replace(tzinfo=UTC)
    return updated


def _merge_report(target: ReconcileReport, source: ReconcileReport) -> None:
    """把单项目对账结果合并回总报告。"""
    target.success = target.success and source.success
    target.bootstrap = target.bootstrap or source.bootstrap
    target.projects_reconciled += source.projects_reconciled
    target.agents_spawned += source.agents_spawned
    target.agents_restored += source.agents_restored
    target.agents_initialized += source.agents_initialized
    target.agents_failed += source.agents_failed
    target.agent_results.extend(source.agent_results)
    target.workspaces_adopted += source.workspaces_adopted
    target.tasks_migrated += source.tasks_migrated
    target.paused += source.paused
    target.dropped += source.dropped
    target.errors.extend(source.errors)
