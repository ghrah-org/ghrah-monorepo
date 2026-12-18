"""项目 Agent 接口的参数数据实体。"""

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProjectAgentCreateDTO:
    """创建项目 Agent 的完整输入。

    协议层将请求上下文中的调用主体与请求参数一起组装成本实体，再交给
    ``ProjectAgents.create``。外部 HTTP/Scheme 调用仍使用同名字段的 JSON 对象。
    """

    principal: str  # 发起创建的调用主体标识，由协议层从已认证上下文注入，不接受调用方自报
    request_id: str  # 幂等请求标识，同一主体下相同请求重放会返回原创建结果
    project_id: str  # 目标项目的标识，新 Agent 归属于该项目
    template_id: str  # 作为创建依据的 Agent 模板标识
    template_revision: int  # 选用的模板修订号，用于固定提示词、模型与能力成员快照
    name: str  # 新 Agent 在项目内的展示名称
    description: str = ""  # 新 Agent 在项目内的用途说明，默认为空字符串
    # 可选的已选能力成员列表；为空时使用模板修订的全部已选成员。
    abilities: Sequence[dict] | None = None
