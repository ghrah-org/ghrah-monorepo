# ruff: noqa: E501
"""Worker 专用的运行进度持久化：经验单元与候选草稿的原子写入。"""

from __future__ import annotations

from typing import Any

from ..domain.models import EvolutionError
from .operations import dumps, get_conn_run, loads, now_text
from .store import EvolutionStore, RunCancelledError


def save_units(
    store: EvolutionStore, run_id: str, units: list[dict[str, Any]], ids: list[str]
) -> None:
    """在运行仍活动且未取消时一次写入 units 并推进到 proposing。"""
    if len(units) != len(ids):
        raise ValueError("units 与标识数量不一致")
    now = now_text(store)
    with store.transaction() as conn:
        row = get_conn_run(conn, run_id)
        if row["cancel_requested"] or row["status"] == "cancelled":
            raise RunCancelledError(run_id)
        if row["status"] != "running":
            raise EvolutionError("RUN_NOT_ACTIVE", "只有执行中的运行可以写经验单元")
        if conn.execute("SELECT 1 FROM experience_units WHERE run_id=?", (run_id,)).fetchone():
            raise EvolutionError("RUN_NOT_ACTIVE", "该运行的经验单元已写入")
        for ordinal, (unit_id, unit) in enumerate(zip(ids, units, strict=True), start=1):
            conn.execute(
                "INSERT INTO experience_units(id,run_id,ordinal,kind,target_member,payload_json,created_at) VALUES (?,?,?,?,?,?,?)",
                (
                    unit_id,
                    run_id,
                    ordinal,
                    str(unit.get("kind", "unknown")),
                    unit.get("target_member"),
                    dumps(unit),
                    now,
                ),
            )
        conn.execute(
            "UPDATE runs SET stage='proposing',revision=revision+1,updated_at=? WHERE id=?",
            (now, run_id),
        )
        store._event(conn, run_id, "units_extracted", {"count": len(units)}, now)


def save_generation(
    store: EvolutionStore,
    run_id: str,
    generation: dict[str, Any],
    proposals: list[dict[str, Any]],
    candidate_ids: list[str],
    *,
    next_stage: str,
) -> None:
    """一次事务保存生成元数据与新候选草稿，并推进阶段。"""
    if len(proposals) != len(candidate_ids):
        raise ValueError("proposals 与候选标识数量不一致")
    now = now_text(store)
    with store.transaction() as conn:
        row = get_conn_run(conn, run_id)
        if row["cancel_requested"] or row["status"] == "cancelled":
            raise RunCancelledError(run_id)
        if row["status"] != "running" or row["stage"] != "proposing":
            raise EvolutionError("RUN_NOT_ACTIVE", "运行不在 proposing 阶段")
        target = loads(row["target_json"])
        for ordinal, (candidate_id, proposal) in enumerate(
            zip(candidate_ids, proposals, strict=True)
        ):
            conn.execute(
                "INSERT INTO candidates(id,run_id,ordinal,generator,target_member,baseline_version_id,baseline_digest,draft_json,diagnosis,evidence_seqs_json,stage_state,revision,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,'draft',1,?,?)",
                (
                    candidate_id,
                    run_id,
                    ordinal,
                    proposal["generator"],
                    target["member"],
                    target["id"],
                    target["digest"],
                    dumps(proposal["draft"]),
                    proposal.get("diagnosis", ""),
                    dumps(proposal.get("evidence_seqs", [])),
                    now,
                    now,
                ),
            )
        conn.execute(
            "UPDATE runs SET generation_json=?,model_call_id=?,stage=?,revision=revision+1,updated_at=? WHERE id=?",
            (
                dumps(generation),
                generation.get("model_call_id"),
                next_stage,
                now,
                run_id,
            ),
        )
        store._event(
            conn,
            run_id,
            "proposed",
            {"generation": generation, "candidate_ids": candidate_ids},
            now,
        )
