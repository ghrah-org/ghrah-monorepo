"""持久化的 ActionChain 节点记录。"""

from dataclasses import fields

from ghrah.legacy.agents.service.chain_records import ActionNode as ActionNode

# 父链分页与节点表都有 sequence 和 node_id，统一从节点表 n 取记录列。
NODE_COLUMNS = ", ".join(f"n.{field.name}" for field in fields(ActionNode))
