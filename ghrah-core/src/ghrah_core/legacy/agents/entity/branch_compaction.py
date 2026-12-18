"""分支压缩的持久请求、领取、摘要生成和结算。"""

from __future__ import annotations

from dataclasses import dataclass

from ghrah_core.legacy.agents.entity.branch_compaction_queue import BranchCompactionLease
from ghrah_core.legacy.chat.actor import Message
from ghrah_core.legacy.communication.records import TurnRecord


@dataclass(frozen=True, slots=True)
class _History:
    first_turn_id: str
    last: TurnRecord
    previous_node_id: str | None
    inputs: tuple[Message, ...]
    replaced: tuple[Message, ...]
    source_size: int


@dataclass(frozen=True, slots=True)
class _Draft:
    history: _History
    text: str
    endpoint: str | None
    revision: str | None
    call_id: str | None


@dataclass(frozen=True, slots=True)
class CompactionPreview:
    """当前领取内生成且尚未采用的缩短输入。"""

    lease: BranchCompactionLease
    draft: _Draft
    inputs: tuple[Message, ...]
