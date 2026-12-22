"""从节点配置和历史根重建分支执行配置。"""

import sqlite3

from ghrah.legacy.agents.entity.branch_configuration import (
    _FORMAT_VERSION,
    BranchBinding,
    BranchConfiguration,
    ConfigurationSnapshot,
)
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.branch_configuration_schema import (
    read_configuration,
    store_configuration,
)
from ghrah.legacy.persistence.database import write_scope


class BranchConfigurations:
    """读取历史配置，并在调用者的提交事务里维护快照。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def at_node(self, branch_id: str, agent_id: str, node_id: str) -> ConfigurationSnapshot:
        """直接读取节点引用的三份完整版本，不使用默认值补救缺失版本。"""
        source, kind, owner, data = read_configuration(self._db, agent_id, node_id)
        try:
            defaults = tuple(BranchBinding.model_validate(row) for row in data.pop("defaults"))
            config = BranchConfiguration.model_validate(data)
        except ValueError as exc:
            raise CoreError("BRANCH_CONFIGURATION_UNAVAILABLE", "节点配置无效") from exc
        return ConfigurationSnapshot(
            branch_id,
            node_id,
            source,
            "default" if kind == "root" else "node",
            config,
            defaults,
            owner != branch_id,
        )

    def seed(self, agent_id: str) -> BranchConfiguration:
        """读取尚未生成链起点时已持久固定的 Agent 根配置。"""
        row = self._db.execute(
            "SELECT configuration FROM agent_configuration_seeds WHERE agent_id = ?",
            (agent_id,),
        ).fetchone()
        if row is None:
            raise CoreError("BRANCH_CONFIGURATION_UNAVAILABLE", "Agent 根配置不可用")
        return BranchConfiguration.model_validate_json(row[0])

    def current(
        self, branch_id: str, agent_id: str, head_node_id: str, *, remember: bool = True
    ) -> ConfigurationSnapshot:
        """读当前分支头的快照，缺失或格式过期时按历史重建。"""
        snapshot = self.at_node(branch_id, agent_id, head_node_id)
        if (
            remember
            and not self._db.execute(
                """SELECT 1 FROM branch_configuration_snapshots WHERE branch_id=?
            AND head_node_id=? AND source_node_id=? AND origin=? AND format_version=?
            AND configuration=?""",
                (
                    branch_id,
                    head_node_id,
                    snapshot.source_node_id,
                    snapshot.origin,
                    _FORMAT_VERSION,
                    snapshot.configuration.model_dump_json(),
                ),
            ).fetchone()
        ):
            with write_scope(self._db):
                self._remember(snapshot)
        return snapshot

    def record(
        self, branch_id: str, node_id: str, configuration: BranchConfiguration
    ) -> ConfigurationSnapshot:
        """在同一事务中固定配置节点的内容并更新分支快照。"""
        store_configuration(self._db, node_id, configuration.model_dump(mode="json"))
        (agent_id,) = self._db.execute(
            "SELECT agent_id FROM agent_events WHERE node_id=?", (node_id,)
        ).fetchone()
        snapshot = self.at_node(branch_id, agent_id, node_id)
        self._remember(snapshot)
        return snapshot

    def _remember(self, snapshot: ConfigurationSnapshot) -> None:
        if not self._db.in_transaction:
            raise RuntimeError("更新分支配置快照需要调用方事务")
        self._db.execute(
            """INSERT INTO branch_configuration_snapshots VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(branch_id) DO UPDATE SET head_node_id = excluded.head_node_id,
                 source_node_id = excluded.source_node_id, origin = excluded.origin,
                 format_version = excluded.format_version,
                 configuration = excluded.configuration""",
            (
                snapshot.branch_id,
                snapshot.head_node_id,
                snapshot.source_node_id,
                snapshot.origin,
                _FORMAT_VERSION,
                snapshot.configuration.model_dump_json(),
            ),
        )
