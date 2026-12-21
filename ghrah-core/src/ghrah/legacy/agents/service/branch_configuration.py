"""从节点配置和历史根重建分支执行配置。"""

import sqlite3

from ghrah.legacy.agents.entity.branch_configuration import (
    BranchConfiguration,
    ConfigurationSnapshot,
)
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.action_chain_nodes import ActionNodes

_FORMAT_VERSION = 2


class BranchConfigurations:
    """读取历史配置，并在调用者的提交事务里维护快照。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def at_node(self, branch_id: str, agent_id: str, node_id: str) -> ConfigurationSnapshot:
        """沿指定节点的祖先取得最近的配置提交或历史根基线。"""
        lineage, params = ActionNodes(self._db).lineage(
            agent_id, node_id, kinds=("configuration_changed",)
        )
        row = self._db.execute(
            lineage
            + """SELECT a.node_id AS source, 'node' AS origin, c.configuration
                 FROM ancestors a JOIN node_configurations c USING (node_id)
                 WHERE a.agent_id = ? ORDER BY a.sequence DESC LIMIT 1""",
            (*params, agent_id),
        ).fetchone()
        if row is None:
            row = self._db.execute(
                """SELECT n.node_id AS source, 'default' AS origin, s.configuration
                   FROM agent_configuration_seeds s JOIN action_chain_nodes n USING (agent_id)
                   WHERE s.agent_id = ? AND n.kind = 'root'""",
                (agent_id,),
            ).fetchone()
        if row is None:
            raise CoreError("BRANCH_CONFIGURATION_UNAVAILABLE", "分支的历史配置不可用")
        return ConfigurationSnapshot(
            branch_id,
            node_id,
            row["source"],
            row["origin"],
            BranchConfiguration.model_validate_json(row["configuration"]),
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
        row = self._db.execute(
            """SELECT source_node_id, origin, configuration FROM branch_configuration_snapshots
               WHERE branch_id = ? AND head_node_id = ? AND format_version = ?""",
            (branch_id, head_node_id, _FORMAT_VERSION),
        ).fetchone()
        if row is not None:
            return ConfigurationSnapshot(
                branch_id,
                head_node_id,
                row["source_node_id"],
                row["origin"],
                BranchConfiguration.model_validate_json(row["configuration"]),
            )
        snapshot = self.at_node(branch_id, agent_id, head_node_id)
        if remember:
            self._remember(snapshot)
        return snapshot

    def record(
        self, branch_id: str, node_id: str, configuration: BranchConfiguration
    ) -> ConfigurationSnapshot:
        """在同一事务中固定配置节点的内容并更新分支快照。"""
        self._db.execute(
            "INSERT INTO node_configurations VALUES (?, ?)",
            (node_id, configuration.model_dump_json()),
        )
        snapshot = ConfigurationSnapshot(branch_id, node_id, node_id, "node", configuration)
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
