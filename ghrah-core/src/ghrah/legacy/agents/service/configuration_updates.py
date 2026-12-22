"""按分支顺序登记完整配置。仅固定新迭代时采用已读到的前缀。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

from ghrah.legacy.agents.entity.branch_configuration import (
    BranchConfiguration,
    ConfigurationSnapshot,
)
from ghrah.legacy.errors import CoreError

if TYPE_CHECKING:
    from ghrah.legacy.agents.service.action_chain import ActionChains


@dataclass(frozen=True, slots=True)
class Update:
    """尚未进入可继承状态的一次完整配置写入。"""

    sequence: int
    revision: str
    configuration: BranchConfiguration


def pending(db: sqlite3.Connection, branch_id: str) -> tuple[Update, ...]:
    """读取未采用的有序版本。"""
    return tuple(
        Update(sequence, revision, BranchConfiguration.model_validate_json(raw))
        for sequence, revision, raw in db.execute(
            """SELECT sequence,revision,configuration FROM branch_configuration_updates
               WHERE branch_id=? AND adopted_node_id IS NULL ORDER BY sequence""",
            (branch_id,),
        )
    )


def describe(db: sqlite3.Connection, snapshot: ConfigurationSnapshot) -> dict:
    """保留生效快照，另列下一次编辑所基于的待采用版本。"""
    value = snapshot.wire()
    if updates := pending(db, snapshot.branch_id):
        value.update(
            pending_count=len(updates),
            configuration_revision=updates[-1].revision,
            pending_configuration=updates[-1].configuration.model_dump(mode="json"),
        )
    return value


def register(
    db: sqlite3.Connection,
    current: ConfigurationSnapshot,
    config: BranchConfiguration,
    request_id: str,
    expected_revision: str | None,
) -> bool | None:
    """返回是否登记新版本，空闲且没有排队版本时由调用方直接写节点。"""
    branch = current.branch_id
    updates = pending(db, branch)
    revision = updates[-1].revision if updates else current.source_node_id
    if (updates or expected_revision is not None) and expected_revision != revision:
        raise CoreError("BRANCH_CONFIGURATION_CONFLICT", "已有新的配置版本，请刷新配置")
    if db.execute(
        """SELECT 1 FROM branch_compaction_requests
                     WHERE branch_id=? AND state='running'""",
        (branch,),
    ).fetchone():
        raise CoreError("CONTEXT_BUSY", "分支正在压缩")
    if config == (updates[-1].configuration if updates else current.configuration):
        return False
    if (
        not updates
        and not db.execute(
            """SELECT 1 FROM deliveries WHERE branch_id=?
           AND state IN ('processing','paused','resume_queued')""",
            (branch,),
        ).fetchone()
    ):
        return None
    db.execute(
        """INSERT INTO branch_configuration_updates
           (branch_id,request_id,revision,expected_head,expected_revision,configuration)
           VALUES (?,?,?,?,?,?)""",
        (branch, request_id, uuid4().hex, current.head_node_id, revision, config.model_dump_json()),
    )
    return True


def adopt(
    db: sqlite3.Connection,
    chains: ActionChains,
    agent: str,
    branch: str,
    head: str,
    updates: tuple[Update, ...],
) -> ConfigurationSnapshot:
    """只采用预算预检前选择的版本，保留预检期间新增的写入。"""
    current = chains.configuration(agent, branch)
    if current.head_node_id != head or pending(db, branch)[: len(updates)] != updates:
        raise CoreError("BRANCH_HEAD_CONFLICT", "固定输入前分支或配置已变更")
    for item in updates:
        node = chains.nodes.append(agent, branch, current.head_node_id, "configuration_changed")
        current = chains.configurations.record(branch, node, item.configuration)
        db.execute(
            "UPDATE branch_configuration_updates SET adopted_node_id=? WHERE sequence=?",
            (node, item.sequence),
        )
    return current
