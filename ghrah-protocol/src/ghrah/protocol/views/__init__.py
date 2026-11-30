# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""跨模块共用视图与资源视图。"""

from __future__ import annotations

from ghrah.protocol.views.common import (
    AckView,
    AgentIdView,
    BranchIdView,
    DeliveryIdView,
    MessageIdListView,
    MessageIdView,
    NodeIdView,
    Operation,
    OperationState,
    OperationView,
    Page,
    SessionIdView,
)
from ghrah.protocol.views.core import (
    AgentStatus,
    BranchView,
    ChainMetaView,
    HistoryView,
    NodeView,
    SessionCatalogView,
    SessionView,
    TrajectoryCatalogView,
    TrajectoryView,
)
from ghrah.protocol.views.observer_room import (
    RoomTranscriptView,
    TranscriptDeliveryView,
    TranscriptEntryView,
    TurnCardView,
    TurnDetailView,
    TurnStatsView,
)

__all__ = [
    "AckView",
    "AgentIdView",
    "AgentStatus",
    "BranchIdView",
    "BranchView",
    "ChainMetaView",
    "DeliveryIdView",
    "HistoryView",
    "MessageIdListView",
    "MessageIdView",
    "NodeIdView",
    "NodeView",
    "Operation",
    "OperationState",
    "OperationView",
    "Page",
    "RoomTranscriptView",
    "TranscriptDeliveryView",
    "TranscriptEntryView",
    "SessionCatalogView",
    "SessionIdView",
    "SessionView",
    "TrajectoryCatalogView",
    "TrajectoryView",
    "TurnCardView",
    "TurnDetailView",
    "TurnStatsView",
]
