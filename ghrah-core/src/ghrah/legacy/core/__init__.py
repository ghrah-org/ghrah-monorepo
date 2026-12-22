"""供受信 Python 宿主装配的 Core 三域入口。"""

import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.ability.records import ToolHandler, ToolRef
from ghrah.legacy.agents.entity.branch_compaction_queue import BranchCompactionLease
from ghrah.legacy.agents.entity.directory import AgentRun, AgentTemplate
from ghrah.legacy.agents.entity.execution_policy import SlotLimits
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.managed_input import HumanInputPort
from ghrah.legacy.agents.entity.turn_contracts import (
    BranchAdmission,
    ModelCandidate,
    ModelToolSupport,
    TurnToolPolicy,
)
from ghrah.legacy.agents.service.action_chain import ActionChains
from ghrah.legacy.agents.service.branch_compaction import BranchCompactions
from ghrah.legacy.agents.service.branch_compaction_queue import recover_branch_compactions
from ghrah.legacy.agents.service.context_operations import ContextOperations
from ghrah.legacy.agents.service.directory import AgentDirectory, retire_runs
from ghrah.legacy.agents.service.history import HistoryQueries
from ghrah.legacy.agents.service.model_usage import ModelUsage
from ghrah.legacy.agents.service.ports import ToolModel
from ghrah.legacy.agents.service.turn_service import TurnExecutor
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication.records import DeliveryClaim, DeliveryRecord, TurnRecord
from ghrah.legacy.communication.service import MessageService
from ghrah.legacy.persistence.action_chain_archives import ActionArchives
from ghrah.legacy.persistence.database import lock_database
from ghrah.legacy.persistence.history import SQLiteHistory, SQLitePayloads
from ghrah.legacy.persistence.schema import initialize_database


@dataclass(frozen=True, slots=True)
class Core:
    """Agent 目录、消息和能力共享同一数据所有者。"""

    agents: AgentDirectory
    messages: MessageService
    abilities: AbilityAccess
    usage: ModelUsage
    history: HistoryQueries
    contexts: ContextOperations
    branch_compactions: BranchCompactions
    _executor: TurnExecutor

    @property
    def archives(self) -> ActionArchives:
        """返回受信 Core 宿主使用的显式节点封存入口。"""
        return self.action_chains.nodes.archives

    @property
    def action_chains(self) -> ActionChains:
        """读取 Core 持久化的 Agent 会话执行链。"""
        return self.messages.action_chains

    async def run_next(self, run: AgentRun, model: ToolModel) -> TurnRecord | None:
        """用宿主提供的模型和获授工具推进该 Agent 的下一个轮次。"""
        return await self._executor.run_next(run, model)

    def claim_next(
        self,
        run: AgentRun,
        slots: int | SlotLimits,
        *,
        local_branches: tuple[str, ...] = (),
        local_deliveries: tuple[DeliveryRecord, ...] = (),
        text_only_model: ModelToolSupport | None = None,
    ) -> DeliveryClaim | None:
        """按候选分支的生效配置为受管运行领取一轮。"""
        return self.messages.claim(
            run,
            slots=slots,
            admission=BranchAdmission(text_only_model),
            local_branches=local_branches,
            local_deliveries=local_deliveries,
        )

    def scheduling_status(
        self,
        run: AgentRun,
        slots: SlotLimits,
        local_deliveries: tuple[DeliveryRecord, ...],
        local_compactions: tuple[BranchCompactionLease, ...] = (),
        *,
        text_only_model: ModelToolSupport | None = None,
    ) -> tuple[int, str | None]:
        """读取与受管领取使用同一准入规则的调度状态。"""
        return self.messages.scheduling_status(
            run,
            slots,
            BranchAdmission(text_only_model),
            local_deliveries,
            local_compactions,
        )

    def claim_work(
        self,
        run: AgentRun,
        slots: SlotLimits,
        *,
        local_deliveries: tuple[DeliveryRecord, ...] = (),
        local_compactions: tuple[BranchCompactionLease, ...] = (),
        text_only_model: ModelToolSupport | None = None,
    ) -> DeliveryClaim | BranchCompactionLease | None:
        """领取能推进分支的对话或摘要工作。"""
        return self.messages.claim_work(
            run,
            slots,
            BranchAdmission(text_only_model),
            local_deliveries,
            local_compactions,
        )

    def model_candidate(
        self,
        run: AgentRun,
        slots: SlotLimits,
        local_deliveries: tuple[DeliveryRecord, ...],
        local_compactions: tuple[BranchCompactionLease, ...] = (),
    ) -> ModelCandidate | None:
        """在领取事务之外给模型宿主提供可预检的候选端点。"""
        return self.messages.model_candidate(run, slots, local_deliveries, local_compactions)

    async def run_claim(
        self,
        claim: DeliveryClaim,
        model: ToolModel,
        signal: TurnSignal,
        *,
        human_input: HumanInputPort | None = None,
    ) -> TurnRecord:
        """以领取绑定的模型和精确取消信号执行一轮。"""
        return await self._executor.execute(claim, model, signal, human_input=human_input)

    def active_branch(self, run: AgentRun) -> str | None:
        """读取当前工具调用所在的分支。"""
        return self._executor.active_branch(run)

    def active_reply(self, run: AgentRun) -> tuple[str, str] | None:
        """读取轮次中当前和上一次模型可见回复。"""
        return self._executor.active_reply(run)

    def active_managed_call(self, run: AgentRun) -> ManagedCallAddress | None:
        """读取当前受管工具的领取和逻辑地址。"""
        return self._executor.active_managed_call(run)

    def agent_turn_completion(
        self,
        principal: str,
        domain_id: str,
        address: ManagedCallAddress,
        *,
        summary: str | None = None,
    ) -> bool:
        """受理宿主为当前工具所在轮次发起的完成请求，由原执行器结算。"""
        return self._executor.completions.request(principal, domain_id, address, summary=summary)

    def active_tool_policy(self, run: AgentRun, entry: ToolRef) -> TurnToolPolicy | None:
        """读取指定系统入口持有的有效领取范围。"""
        return self._executor.active_tool_policy(run, entry)


@contextmanager
def open_core(
    database: Path,
    *,
    templates: Iterable[AgentTemplate] = (),
    tools: Mapping[ToolRef, ToolHandler] | None = None,
) -> Iterator[Core]:
    """独占打开三域数据库，受信宿主负责调用方身份与进程回执。"""
    with (
        lock_database(database) as path,
        closing(sqlite3.connect(path, isolation_level=None, timeout=0.25)) as db,
    ):
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        agents = AgentDirectory(db, templates)
        initialize_database(db)
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = FULL")
        retire_runs(db)
        abilities = AbilityAccess(db, tools or {})
        messages = MessageService(db, abilities)
        messages.action_chains.nodes.archives.recover()
        messages.human_inputs.maintain(recover=True)
        usage = ModelUsage(db)
        contexts = ContextOperations(db, agents, messages, abilities)
        recover_branch_compactions(db)
        compactions = BranchCompactions(db, messages.action_chains, usage)
        try:
            yield Core(
                agents,
                messages,
                abilities,
                usage,
                HistoryQueries(
                    SQLiteHistory(db, messages.action_chains.nodes), payloads=SQLitePayloads(db)
                ),
                contexts,
                compactions,
                TurnExecutor(db, messages, abilities, usage, compactions),
            )
        finally:
            retire_runs(db)
