"""Agent 的事件、节点状态、轮次与迭代历史。"""

from typing import TYPE_CHECKING

from .service import HistoryQueries

if TYPE_CHECKING:
    from ghrah.legacy.agents.service.history_compat import AgentHistory

__all__ = ["AgentHistory", "HistoryQueries"]


def __getattr__(name: str) -> type[HistoryQueries]:
    """旧构造入口按需装配，普通查询无需导入 SQLite 适配器。"""
    if name == "AgentHistory":
        from ghrah.legacy.agents.service.history_compat import AgentHistory

        return AgentHistory
    raise AttributeError(name)
