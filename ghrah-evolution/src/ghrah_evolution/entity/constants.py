# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 领域共享的只读常量。"""

from __future__ import annotations

__all__ = ["ACTIVE_STATUSES", "STAGE_ORDER"]

STAGE_ORDER: tuple[str, ...] = ("ingest", "analysis", "synthesis", "aggregate", "evaluation")

ACTIVE_STATUSES: frozenset[str] = frozenset(
    {"ingesting", "analyzing", "running", "aggregating", "evaluating"}
)
