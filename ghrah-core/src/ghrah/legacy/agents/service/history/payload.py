"""按受管工具的调用地址和当时的预算读取分支正文。"""

from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress

from .ports import PayloadReader


def read_payload(
    reader: PayloadReader, address: ManagedCallAddress, file_ref: str, offset: int, limit: int
) -> dict:
    """只使用受信地址定位文件，不接收调用方指定的 Agent 或分支。"""
    budget = reader.saved_limit(address.turn_id, address.model_step)
    return reader.page(address.agent_id, address.branch_id, file_ref, offset, limit, budget)
