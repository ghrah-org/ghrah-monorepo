"""供受信 Python 宿主装配的 Core 三域入口。"""

import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .ability_access import AbilityAccess
from .ability_records import ToolHandler, ToolRef
from .agent_directory import AgentDirectory, AgentRun, AgentTemplate, retire_runs
from .core_schema import initialize_database
from .database import lock_database
from .message_records import TurnRecord
from .message_service import MessageService
from .turn_executor import ToolModel, TurnExecutor


@dataclass(frozen=True, slots=True)
class Core:
    """Agent 目录、消息和能力共享同一数据所有者。"""

    agents: AgentDirectory
    messages: MessageService
    abilities: AbilityAccess
    _executor: TurnExecutor

    async def run_next(self, run: AgentRun, model: ToolModel) -> TurnRecord | None:
        """用宿主提供的模型和获授工具推进该 Agent 的下一个轮次。"""
        return await self._executor.run_next(run, model)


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
        abilities = AbilityAccess(db, tools or {})
        try:
            yield Core(
                agents,
                messages,
                abilities,
                TurnExecutor(agents, messages, abilities),
            )
        finally:
            retire_runs(db)
