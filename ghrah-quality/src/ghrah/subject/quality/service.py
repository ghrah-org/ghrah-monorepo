# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查的对外门面：create / status / result / list / recover。

这是"耗时的离线任务"的标准三件套（外加列表和恢复）：``create`` 立刻返回
``check_id``，两个查询接口都用它定位，``list`` 用来回答"这机器上都跑过什么"。

三个刻意的行为：

- **``create`` 同步做装配**：包读不了就直接抛输入错误，不产 ``check_id``——不让调用方
  拿着一个注定失败的 id 去轮询；
- **模型端点在建任务前解析**：端点名写错立刻 ``unavailable``，不浪费一次任务；
- **查询读任务库，崩溃后能续跑**：任务行与取证快照都在 SQLite 里，进程挂掉后下一次
  访问同一个 root 会按心跳认领遗留任务（CAS 认领，多进程不会重复执行），
  所以 ``status`` / ``result`` / ``list`` 不依赖发起进程的存活。

恢复认领在 ``service_recovery``，模型端点解析与引擎构造见 ``service_engine``，
模块配置与 agentconf 发现见 ``service_config``；本模块保留对外门面与查询语义。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ghrah.subject.quality.engine.base import CheckEngine
from ghrah.subject.quality.errors import (
    QualityCheckError,
    QualityNotReadyError,
    QualityRequestError,
    QualityUnavailableError,
)
from ghrah.subject.quality.models import (
    Budget,
    CheckReport,
    CheckState,
    CheckStatus,
    CheckSummary,
    CheckTask,
    Page,
    QualityCheckHandle,
    utc_now,
)
from ghrah.subject.quality.paths import is_subpath
from ghrah.subject.quality.report import validate_report
from ghrah.subject.quality.runner import CheckRunner
from ghrah.subject.quality.service_config import (
    QualityCheckSettings,
    discover_tool_capable_endpoints,
)
from ghrah.subject.quality.service_engine import _EngineFactoryMixin
from ghrah.subject.quality.service_recovery import _RecoveryMixin
from ghrah.subject.quality.store import CheckStore
from ghrah.subject.quality.task import build_task

__all__ = [
    "QualityCheckService",
    "QualityCheckSettings",
    "discover_tool_capable_endpoints",
]

type EngineFactory = Callable[[CheckTask, CheckStore], CheckEngine]
"""引擎工厂：测试注入确定性引擎，生产用默认的 agent 引擎。"""


class QualityCheckService(_RecoveryMixin, _EngineFactoryMixin):
    """质量检查服务。

    Args:
        settings: 模块配置；``None`` 用默认值
        engine_factory: 引擎工厂（测试注入）；``None`` 表示按端点创建 agent 引擎
    """

    def __init__(
        self,
        *,
        settings: QualityCheckSettings | None = None,
        engine_factory: EngineFactory | None = None,
    ) -> None:
        self._settings = settings or QualityCheckSettings()
        self._engine_factory = engine_factory
        self._runner = CheckRunner(
            concurrency=self._settings.concurrency,
            stale_after_s=self._settings.stale_after_s,
            heartbeat_interval_s=self._settings.heartbeat_interval_s,
        )
        self._stores: dict[Path, CheckStore] = {}
        self._recovered: set[Path] = set()

    @property
    def settings(self) -> QualityCheckSettings:
        """当前配置（只读）。"""

        return self._settings

    # ── 创建 ──

    async def create(
        self,
        *,
        root: str | Path,
        package: str | Path,
        skill: str | None = None,
        project_id: str | None = None,
        model_endpoint: str | None = None,
        budget: Budget | None = None,
        auto_start: bool = True,
    ) -> QualityCheckHandle:
        """创建一次检查任务并立即返回句柄。

        Args:
            root: 任务存储根目录（必须是绝对路径，且不得落在被检查包内）
            package: ability 包根目录
            skill: 目标 skill 成员键；包内只有一个成员时可省略
            project_id: 任务归属的 Project（列表过滤用；与判定无关）
            model_endpoint: 本次检查的模型端点名（覆盖配置默认值）
            budget: 本次检查的预算（覆盖配置默认值）
            auto_start: ``True`` 创建即执行；``False`` 只入库，等 ``start`` 显式启动
                （页面上"先创建、后点启动"的流程用它）

        Returns:
            任务句柄：``check_id`` / ``state`` / ``check_dir``

        Raises:
            QualityRequestError: ``root`` / ``package`` 参数不合法
            QualityInputError: 包内容不合法
            QualityUnavailableError: 模型端点解析失败或任务目录不可写
        """

        root_path = Path(root)
        package_path = Path(package)
        if not root_path.is_absolute():
            raise QualityRequestError("root 必须是绝对路径")
        if not package_path.is_dir():
            raise QualityRequestError(f"能力包目录不存在: {package_path}")
        if is_subpath(root_path, package_path):
            raise QualityRequestError("root 不得落在被检查的能力包内（检查不写包内文件）")

        store = await self._ensure_ready(root_path)
        task, facts = build_task(
            package=package_path,
            skill=skill,
            project_id=project_id,
            model_endpoint=model_endpoint,
            budget=budget or self._budget(),
            created_at=utc_now(),
        )
        if not auto_start:
            # 待启动：不解析模型端点、不建引擎，端点问题留到点「启动」时再报。
            directory = store.create(task, facts, state=CheckState.PENDING)
            return QualityCheckHandle(
                check_id=task.check_id,
                state=CheckState.PENDING,
                check_dir=str(directory),
            )
        engine = self._make_engine(task, store)
        directory = store.create(task, facts)
        self._runner.submit(task=task, facts=facts, store=store, engine=engine, attempts=0)
        return QualityCheckHandle(
            check_id=task.check_id,
            state=CheckState.QUEUED,
            check_dir=str(directory),
        )

    async def start(self, *, root: str | Path, check_id: str) -> CheckStatus:
        """启动一条待启动（或被中断）的任务；``failed`` 任务按「从头开始」重试。

        这是页面「启动 / 重试」按钮的实现：用户显式点一次，任务才进入执行。只有 `failed`
        能重试（`cancelled` 是用户主动结束的终态，不在这里复活），且重试次数不设上限；
        已经完成的任务不能启动；被其它活进程持有的任务也不抢。重试不复用旧快照——重新
        读包、重新取证后再入队，避免用已经变过的包内容跑第二次。

        Raises:
            QualityNotFoundError: 任务不存在
            QualityNotReadyError: 状态不可启动/不可重试，或已被其它执行者认领
            QualityInputError: 重试时能力包已不可读或成员选择不再合法
            QualityUnavailableError: 模型端点不可用，或执行器已关闭
        """

        store = await self._ensure_ready(root)
        current = store.read_status(check_id)
        if current.state is CheckState.FAILED:
            snapshot = store.read_task(check_id)
            task, facts = build_task(
                package=Path(snapshot.ability.path),
                skill=snapshot.target_skill,
                project_id=snapshot.project_id,
                model_endpoint=snapshot.model_endpoint,
                budget=snapshot.budget,
                check_id=snapshot.check_id,
                created_at=snapshot.created_at,
            )
            recovered = store.claim_for_retry(check_id, task=task, facts=facts)
        else:
            recovered = store.claim_for_start(check_id)
        try:
            engine = self._make_engine(recovered.task, store)
        except QualityCheckError as exc:
            store.mark_failed(check_id, exc.code, str(exc))
            raise
        try:
            self._runner.submit(
                task=recovered.task,
                facts=recovered.facts,
                store=store,
                engine=engine,
                attempts=recovered.attempts,
            )
        except RuntimeError as exc:
            store.mark_failed(check_id, "runner_closed", str(exc))
            raise QualityUnavailableError("执行器已关闭，无法启动任务") from exc
        return await self.status(root=root, check_id=check_id)

    async def cancel(self, *, root: str | Path, check_id: str) -> CheckStatus:
        """结束一条还没结束的任务（页面「结束任务」按钮）。

        先取消本进程内的执行协程，再把任务行 CAS 成 ``cancelled``。任务不在本进程内
        （例如进程已死、或由另一个实例执行）时只能改库：杀不掉另一个进程，但它的结果
        会因状态已变而写不回去，任务不会"又活过来"。

        Raises:
            QualityNotFoundError: 任务不存在
            QualityNotReadyError: 任务已经结束（done / failed / cancelled）
            QualityUnavailableError: 任务库不可用
        """

        store = await self._ensure_ready(root)
        # 先落 cancelled 再取消协程：执行器的终态写入带 state CAS，迟到的
        # interrupted/failed 不会把用户主动结束的任务改回去。
        cancelled = store.mark_cancelled(check_id)
        self._runner.cancel(check_id)
        return cancelled

    def _resolve_endpoint(self, task: CheckTask) -> str:
        """确定本次检查使用的模型端点。

        解析顺序（越靠前越优先，绝不"猜一个"）：

        1. 请求里的 ``model_endpoint``（调用方可以传当前 Agent 已配置的端点）；
        2. 装配层注入的 ``default_model_endpoint``；
        3. agentconf 里**唯一**支持函数调用的 llm 端点（即"引用原本的模型配置"）；
        4. 都不成立时抛 ``UNAVAILABLE``：多个候选会连同候选名一起返回，让调用方
           一行配置解决，而不是让框架随便挑一个。

        Raises:
            QualityUnavailableError: 没有可用端点或有多个候选
        """

        explicit = (task.model_endpoint or self._settings.default_model_endpoint or "").strip()
        if explicit:
            return explicit

        candidates = discover_tool_capable_endpoints(self._settings.agentconf_db_path)
        if len(candidates) == 1:
            return candidates[0]
        if not candidates:
            raise QualityUnavailableError(
                "agentconf 里没有支持函数调用的 llm 端点；"
                "请先在 agentconf 配置模型，或在装配层设置 default_model_endpoint",
            )
        raise QualityUnavailableError(
            f"agentconf 有多个可用端点 {candidates}，无法自动选择；"
            "请显式指定 model_endpoint，或在装配层设置 default_model_endpoint",
        )

    # ── 查询 ──

    async def status(self, *, root: str | Path, check_id: str) -> CheckStatus:
        """查询任务状态（读任务库 + 跨进程投影）。

        Raises:
            QualityNotFoundError: 任务不存在
        """

        store = await self._ensure_ready(root)
        status = store.read_status(check_id)
        projected = self._runner.project_state(status)
        if projected is not status.state:
            return status.model_copy(update={"state": projected})
        return status

    async def result(self, *, root: str | Path, check_id: str) -> CheckReport:
        """读取报告。

        Raises:
            QualityNotFoundError: 任务不存在
            QualityNotReadyError: 任务未完成（携带当前状态）
            QualityReportError: 报告自检不通过
        """

        status = await self.status(root=root, check_id=check_id)
        if status.state is not CheckState.DONE:
            raise QualityNotReadyError(
                f"任务尚未产出报告（当前状态 {status.state}）",
                state=str(status.state),
            )
        store = await self._ensure_ready(root)
        report = store.read_report(check_id)
        if report is None:
            raise QualityNotReadyError("任务标记为完成但报告缺失", state=str(status.state))
        validate_report(report)
        return report

    async def list(
        self,
        *,
        root: str | Path,
        limit: int = 50,
        cursor: str | None = None,
        project_id: str | None = None,
    ) -> Page[CheckSummary]:
        """列出根下的任务（创建时间降序）。

        Args:
            root: 任务存储根目录
            limit: 本页条数（1–500）
            cursor: 上一页返回的 ``next_cursor``
            project_id: 只看该 Project 的任务；``None`` 表示不按 Project 过滤

        Returns:
            摘要分页；``state`` 已按跨进程投影修正
        """

        store = await self._ensure_ready(root)
        page = store.list_summaries(limit=limit, cursor=cursor, project_id=project_id)
        items = [
            item.model_copy(
                update={
                    "state": self._runner.resolve_state(
                        check_id=item.check_id,
                        state=item.state,
                        owner_pid=item.owner_pid,
                        started_at=item.started_at,
                        heartbeat_at=item.heartbeat_at,
                    )
                }
            )
            for item in page.items
        ]
        return Page[CheckSummary](
            items=items,
            next_cursor=page.next_cursor,
            has_more=page.has_more,
        )

    async def aclose(self) -> None:
        """取消在跑任务并关闭任务库（幂等）。"""

        await self._runner.aclose()
        for store in self._stores.values():
            store.close()
        self._stores.clear()
        self._recovered.clear()

    async def wait_idle(self, *, timeout_s: float | None = None) -> bool:
        """等本服务手上的任务全部结束（worker 的 ``--once`` 与优雅退出用）。

        Args:
            timeout_s: 最长等待秒数；``None`` 表示一直等

        Returns:
            ``True`` 表示已空闲；``False`` 表示超时
        """

        return await self._runner.wait_idle(timeout_s=timeout_s)
