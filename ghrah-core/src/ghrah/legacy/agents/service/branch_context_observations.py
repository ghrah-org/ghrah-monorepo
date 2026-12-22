"""分支最近一次模型预算和自动压缩状态的持久读面。"""

import sqlite3
from typing import Literal

from ghrah.legacy.agents.entity.turn_contracts import ModelInputBudget
from ghrah.legacy.communication.records import DeliveryClaim

type AutomaticState = Literal["running", "compacted", "unchanged", "failed"]

COMPACTION_WATERMARK = 85

_BUDGET_FIELDS = (
    "encoded_bytes",
    "ipc_limit_bytes",
    "estimated_input_tokens",
    "context_window_tokens",
    "reserved_output_tokens",
)


class BranchContextObservations:
    """记录预检和自动压缩结果，轮次退场后把未结算压缩显示为中断。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def record_budget(self, claim: DeliveryClaim, budget: ModelInputBudget) -> None:
        """保存有效领取最近一次实际组装的预算。"""
        config = claim.configuration.configuration
        options = config.model_options
        self._db.execute(
            """INSERT INTO branch_context_observations (
                   branch_id, encoded_bytes, ipc_limit_bytes, estimated_input_tokens,
                   context_window_tokens, reserved_output_tokens, budget_model_endpoint,
                   budget_compaction_threshold, budget_observed_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
               ON CONFLICT(branch_id) DO UPDATE SET
                   encoded_bytes = excluded.encoded_bytes,
                   ipc_limit_bytes = excluded.ipc_limit_bytes,
                   estimated_input_tokens = excluded.estimated_input_tokens,
                   context_window_tokens = excluded.context_window_tokens,
                   reserved_output_tokens = excluded.reserved_output_tokens,
                   budget_model_endpoint = excluded.budget_model_endpoint,
                   budget_compaction_threshold = excluded.budget_compaction_threshold,
                   budget_observed_at = excluded.budget_observed_at""",
            (
                claim.turn.delivery.branch_id,
                *(getattr(budget, field) for field in _BUDGET_FIELDS),
                config.model_endpoint,
                (options.compaction_threshold or COMPACTION_WATERMARK)
                if options.compaction_mode in (None, "auto")
                else None,
            ),
        )

    def record_automatic(
        self, claim: DeliveryClaim, state: AutomaticState, reason: str | None = None
    ) -> None:
        """保存有效领取最近一次自动压缩的阶段及原因。"""
        delivery = claim.turn.delivery
        self._db.execute(
            """INSERT INTO branch_context_observations (
                   branch_id, automatic_delivery_id, automatic_generation,
                   automatic_state, automatic_reason
               ) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(branch_id) DO UPDATE SET
                   automatic_delivery_id = excluded.automatic_delivery_id,
                   automatic_generation = excluded.automatic_generation,
                   automatic_state = excluded.automatic_state,
                   automatic_reason = excluded.automatic_reason""",
            (
                delivery.branch_id,
                delivery.delivery_id,
                delivery.execution_generation,
                state,
                reason,
            ),
        )

    def read(self, branch_id: str) -> dict:
        """读取分支预算及压缩状态，未知预算与实际零值分别保留。"""
        row = self._db.execute(
            """SELECT o.*, t.turn_id, d.state AS delivery_state, d.execution_generation
               FROM branch_context_observations o
               LEFT JOIN deliveries d ON d.delivery_id = o.automatic_delivery_id
               LEFT JOIN turns t ON t.delivery_id = d.delivery_id
               WHERE o.branch_id = ?""",
            (branch_id,),
        ).fetchone()
        if row is None:
            return {"budget": None, "automatic": None}
        budget = None
        if row["encoded_bytes"] is not None:
            budget = {field: row[field] for field in _BUDGET_FIELDS}
            budget["model_endpoint"] = row["budget_model_endpoint"]
            budget["observed_at"] = row["budget_observed_at"]
            budget["compaction_threshold"] = row["budget_compaction_threshold"]
        state, reason = row["automatic_state"], row["automatic_reason"]
        if state == "running" and (
            row["delivery_state"] != "processing"
            or row["automatic_generation"] != row["execution_generation"]
        ):
            state, reason = "interrupted", "CONTEXT_INTERRUPTED"
        automatic = {"turn_id": row["turn_id"], "state": state, "reason": reason} if state else None
        return {"budget": budget, "automatic": automatic}
