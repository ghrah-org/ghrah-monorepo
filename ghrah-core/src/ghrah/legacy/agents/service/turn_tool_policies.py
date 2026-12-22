"""领取和迭代时写入的工具声明、效果范围与调度证据。"""

import json
import sqlite3
from dataclasses import asdict, replace

from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.agents.entity.branch_configuration import (
    BranchConfiguration,
    ConfigurationSnapshot,
)
from ghrah.legacy.agents.entity.turn_contracts import (
    ModelCandidate,
    ModelToolSupport,
    TurnAdmission,
    TurnToolPolicy,
)
from ghrah.legacy.agents.service.branch_tools import resolve_branch_tools
from ghrah.legacy.errors import CoreError


class TurnToolPolicies:
    """分别记录调度准入与每次迭代实际采用的声明。"""

    def __init__(self, db: sqlite3.Connection, abilities: AbilityAccess) -> None:
        self._db, self._abilities = db, abilities

    def has_tools(self, agent_id: str, config: BranchConfiguration) -> bool:
        """判断候选是否需要预检模型端点的工具能力。"""
        return config.model_options.tools is not False and bool(
            resolve_branch_tools(self._abilities, agent_id, config).managed
        )

    def decide(
        self,
        agent_id: str,
        delivery_id: str,
        config: BranchConfiguration,
        *,
        plain: bool,
        forced: TurnAdmission | None,
        evidence: ModelToolSupport | None,
        resume_turn_id: str | None = None,
        legacy: bool = False,
    ) -> TurnToolPolicy:
        """为候选解析声明、目标及槽位准入，忽略属于其他候选的端点证据。"""
        tools = resolve_branch_tools(self._abilities, agent_id, config)
        match = (
            evidence
            if evidence
            and evidence.candidate
            == ModelCandidate(delivery_id, config.model_endpoint, config.model_options.tools)
            else None
        )
        tool_support = match.supports_tool_calls if match else None
        if config.model_options.tools is False:
            tool_support = False
        managed = tools.managed if tool_support is not False else ()
        if resume_turn_id is not None:
            known = {
                (row["binding_id"], row["tool_name"], tuple(json.loads(row["tool_ref"])))
                for row in self._db.execute(
                    "SELECT DISTINCT binding_id, tool_name, tool_ref FROM managed_tool_calls "
                    "WHERE turn_id = ? AND tool_ref IS NOT NULL",
                    (resume_turn_id,),
                )
            }
            if known:
                managed = tuple(
                    tool
                    for tool in managed
                    if (
                        tool.binding_id,
                        tool.name,
                        (tool.ref.package, tool.ref.version, tool.ref.member),
                    )
                    in known
                )
            # 旧领取没有记录可达的按需目标。
            tools = replace(tools, on_demand_targets=())
        if not plain:
            exclusive, reason = True, "structured_input"
        elif forced is not None:
            exclusive, reason = forced is TurnAdmission.EXCLUSIVE, "host_admission"
        elif config.tool_mode == "text_only":
            exclusive, reason = False, "text_only_policy"
        elif tool_support is False:
            exclusive, reason = False, "endpoint_tools_unsupported"
        elif managed or (legacy and tools.legacy):
            exclusive = True
            reason = "on_demand_scope" if tools.on_demand_targets else "tool_declarations"
        else:
            exclusive, reason = False, "no_managed_tools"
        refs = {tool.ref for tool in managed}
        return TurnToolPolicy(
            mode=config.tool_mode,
            endpoint=config.model_endpoint,
            endpoint_revision=match.revision if match else None,
            supports_tool_calls=tool_support,
            exclusive=exclusive,
            reason=reason,
            conversation=tuple(
                ref
                for ref in self._abilities.granted_members(agent_id)
                if self._abilities.conversation_available(ref)
            ),
            managed=managed if exclusive else (),
            legacy=tools.legacy if exclusive and tool_support is not False else (),
            direct_targets=tuple(t for t in tools.direct_targets if t.ref in refs)
            if exclusive
            else (),
            on_demand_targets=tools.on_demand_targets if exclusive and managed else (),
        )

    def read(self, turn_id: str, configuration: ConfigurationSnapshot) -> TurnToolPolicy | None:
        """恢复原记录并复核其配置节点地址。"""
        row = self._db.execute(
            "SELECT configuration_node_id, policy FROM turn_tool_snapshots "
            "WHERE turn_id = ? ORDER BY iteration DESC LIMIT 1",
            (turn_id,),
        ).fetchone()
        if row is None:
            return None
        if row["configuration_node_id"] != configuration.source_node_id:
            raise CoreError("STALE_DELIVERY", "轮次工具快照与配置节点不一致")
        return TurnToolPolicy.model_validate_json(row["policy"])

    def record(
        self,
        turn_id: str,
        configuration: ConfigurationSnapshot,
        policy: TurnToolPolicy,
        *,
        iteration: int = -1,
    ) -> None:
        """以 -1 标记领取准入，非负序号对应已固定输入。"""
        if not self._db.in_transaction:
            raise RuntimeError("工具快照须在事务内提交")
        self._db.execute(
            "INSERT INTO turn_tool_snapshots (turn_id, iteration, configuration_node_id, policy) "
            "VALUES (?, ?, ?, ?)",
            (turn_id, iteration, configuration.source_node_id, policy.model_dump_json()),
        )

    def latest(self, agent_id: str, branch_id: str) -> dict | None:
        """返回最近已领取轮次的实际声明及端点证据，供分支管理使用。"""
        row = self._db.execute(
            """SELECT t.turn_id, s.configuration_node_id, s.policy
               FROM turn_tool_snapshots s JOIN turns t USING (turn_id)
               JOIN deliveries d USING (delivery_id)
               WHERE d.agent_id = ? AND d.branch_id = ?
               ORDER BY d.sequence DESC,s.iteration DESC LIMIT 1""",
            (agent_id, branch_id),
        ).fetchone()
        if row is None:
            return None
        policy = TurnToolPolicy.model_validate_json(row["policy"])
        return {
            "turn_id": row["turn_id"],
            "source_node_id": row["configuration_node_id"],
            "mode": policy.mode,
            "endpoint": policy.endpoint,
            "endpoint_revision": policy.endpoint_revision,
            "supports_tool_calls": policy.supports_tool_calls,
            "exclusive": policy.exclusive,
            "reason": policy.reason,
            "declarations": [
                {"name": tool.name, "binding_id": tool.binding_id, "ref": asdict(tool.ref)}
                for tool in policy.managed
            ],
            "direct_targets": [asdict(target) for target in policy.direct_targets],
            "on_demand_count": len(policy.on_demand_targets),
            "on_demand_targets": [asdict(target) for target in policy.on_demand_targets[:20]],
        }
