"""供受信 Python 宿主装配的 Core 三域入口。"""

import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import ToolHandler, ToolRef
from ghrah.agents.action_chain import ActionChains
from ghrah.agents.context_operations import ContextOperations
from ghrah.agents.directory import AgentDirectory, AgentRun, AgentTemplate, retire_runs
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.managed_input import HumanInputPort
from ghrah.agents.model_usage import ModelUsage
from ghrah.agents.turn_executor import ToolModel, TurnExecutor, TurnSignal
from ghrah.communication.records import DeliveryClaim, TurnRecord
from ghrah.communication.service import MessageService
from ghrah.persistence.database import lock_database
from ghrah.persistence.schema import initialize_database


@dataclass(frozen=True, slots=True)
class Core:
    """Agent 目录、消息和能力共享同一数据所有者。"""

    agents: AgentDirectory
    messages: MessageService
    abilities: AbilityAccess
    usage: ModelUsage
    contexts: ContextOperations
    _executor: TurnExecutor

    @property
    def action_chains(self) -> ActionChains:
        """读取 Core 持久化的 Agent 会话执行链。"""
        return self.messages.action_chains

    async def run_next(self, run: AgentRun, model: ToolModel) -> TurnRecord | None:
        """用宿主提供的模型和获授工具推进该 Agent 的下一个轮次。"""
        return await self._executor.run_next(run, model)

    def claim_next(
        self, run: AgentRun, slots: int, *, local_branches: tuple[str, ...] = ()
    ) -> DeliveryClaim | None:
        """为受管运行领取一轮，已发布工具的轮次只使用独占槽。"""
        return self.messages.claim(
            run,
            slots=slots,
            allow_shared=slots > 1 and not self.abilities.tools(run),
            local_branches=local_branches,
        )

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

    def active_session(self, run: AgentRun) -> str | None:
        """读取当前工具调用所在的会话。"""
        return self._executor.active_session(run)

    def active_reply(self, run: AgentRun) -> tuple[str, str] | None:
        """读取轮次中当前和上一次模型可见回复。"""
        return self._executor.active_reply(run)

    def active_managed_call(self, run: AgentRun) -> ManagedCallAddress | None:
        """读取当前受管工具的领取和逻辑地址。"""
        return self._executor.active_managed_call(run)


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
        messages = MessageService(db)
        messages.human_inputs.maintain(recover=True)
        abilities = AbilityAccess(db, tools or {})
        usage = ModelUsage(db)
        contexts = ContextOperations(db, agents, messages, usage)
        contexts.recover()
        try:
            yield Core(
                agents,
                messages,
                abilities,
                usage,
                contexts,
                TurnExecutor(db, messages, abilities, usage),
            )
        finally:
            retire_runs(db)
