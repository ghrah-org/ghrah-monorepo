# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务仓储的 SQLite 适配器：包装现有 ``TaskStore``，SQL 细节留在这一层。"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ghrah_evolution.core import TaskStore
from ghrah_evolution.core.tasks.service import create_task as _create_task
from ghrah_evolution.entity.views import TaskSummaryRow
from ghrah_evolution.ports.task_repository import (
    ExecutionRequest,
    SelectedTrajectory,
    StoredRequest,
)

__all__ = ["SqliteTaskRepository"]


class SqliteTaskRepository:
    """基于 ``<root>/evolution.db`` 的任务仓储；每次操作短暂打开连接。"""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)
        self._db = self._root / "evolution.db"

    def _store(self) -> TaskStore:
        return TaskStore(self._db)

    def exists(self) -> bool:
        """任务库文件是否已存在。"""
        return self._db.is_file()

    def list_tasks(self, *, status: str | None = None) -> tuple[Any, ...]:
        """按状态过滤列出任务记录。"""
        with self._store() as store:
            return tuple(store.list_tasks(status=status))

    def list_task_summaries(
        self, *, limit: int, cursor: tuple[str, str] | None, status: str | None
    ) -> tuple[TaskSummaryRow, ...]:
        """把 TaskStore 的摘要行映射为对象记录。"""
        with self._store() as store:
            rows = store.list_task_summaries(limit=limit, cursor=cursor, status=status)
        return tuple(
            TaskSummaryRow(
                task_id=str(row["task_id"]),
                status=str(row["status"]),
                created_at=str(row["created_at"]),
                started_at=row["started_at"],
                finished_at=row["finished_at"],
                result_version=row["result_version"],
                error_code=row["error_code"],
                ability_full_name=row["ability_full_name"],
                ability_version=row["ability_version"],
                subtask_count=int(row["subtask_count"] or 0),
                stage_count=int(row["stage_count"] or 0),
                decision=row["decision"],
                payload_bytes=int(row["payload_bytes"] or 0),
            )
            for row in rows
        )

    def get_task(self, task_id: str) -> Any:
        """读取任务行。"""
        with self._store() as store:
            return store.get_task(task_id)

    def get_task_bundle(self, task_id: str) -> Any:
        """读取任务详情聚合。"""
        with self._store() as store:
            return store.get_task_bundle(task_id)

    def get_task_view_bundle(self, task_id: str) -> Any:
        """读取任务视图聚合。"""
        with self._store() as store:
            return store.get_task_view_bundle(task_id)

    def get_state(self, task_id: str, stage: str) -> Any:
        """读取阶段状态。"""
        with self._store() as store:
            return store.get_state(task_id, stage)

    def get_stored_request(self, task_id: str) -> StoredRequest:
        """读取任务上下文中保存的执行请求参数。"""
        with self._store() as store:
            context = store.get_context(task_id).context
        raw = context.get("request") if isinstance(context, dict) else None
        request = raw if isinstance(raw, dict) else {}
        return StoredRequest(
            model_endpoint=str(request.get("model_endpoint") or ""),
            mode=str(request.get("mode") or ""),
        )

    def create_task(
        self,
        *,
        task_id: str,
        ability: Any,
        source: Path,
        check_report: Mapping[str, Any],
        created_at: str,
        session_ids: tuple[str, ...] | None,
        selections: tuple[SelectedTrajectory, ...] | None,
    ) -> Any:
        """调用领域创建函数并冻结公共输入。"""
        selection_items = (
            [
                {
                    "project_id": item.project_id,
                    "session_id": item.session_id,
                    "source_db": str(item.source_db),
                }
                for item in selections
            ]
            if selections
            else None
        )
        return _create_task(
            task_id=task_id,
            ability=ability,
            source=source,
            check_report=dict(check_report),
            out_root=self._root,
            created_at=created_at,
            session_ids=session_ids,
            selections=selection_items,
        )

    def save_request(self, task_id: str, request: ExecutionRequest) -> None:
        """把执行请求写入任务公共上下文的 ``request`` 字段。"""
        payload = {
            "source_db": request.source_db,
            "sources": list(request.sources),
            "ability_root": request.ability_root,
            "model_endpoint": request.model_endpoint,
            "session_ids": list(request.session_ids),
            "selections": [
                {
                    "project_id": item.project_id,
                    "session_id": item.session_id,
                    "source_db": str(item.source_db),
                }
                for item in request.selections
            ],
            "mode": request.mode,
        }
        with self._store() as store:
            context = store.get_context(task_id).context
            updated = dict(context)
            updated["request"] = payload
            store.update_context(task_id, updated)

    def enqueue_task(self, task_id: str) -> bool:
        """把 created 任务原子地置为 queued。"""
        with self._store() as store:
            return store.enqueue_task(task_id)

    def claim_task(self, task_id: str, *, started_at: str) -> bool:
        """把 queued 任务原子地置为 ingesting。"""
        with self._store() as store:
            return store.claim_task(task_id, started_at=started_at)

    def reset_failed_task(self, task_id: str) -> bool:
        """把 failed 任务原地重置为 created。"""
        with self._store() as store:
            return store.reset_failed_task(task_id)

    def delete_states(self, task_id: str) -> int:
        """删除任务的全部阶段状态。"""
        with self._store() as store:
            return store.delete_states(task_id)

    def update_task(self, task_id: str, **changes: Any) -> Any:
        """按字段更新任务行。"""
        with self._store() as store:
            return store.update_task(task_id, **changes)
