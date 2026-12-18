"""各接口模块的参数数据实体定义。

本包只承载进入 Subject 应用服务之前的输入数据，不包含持久化模型或领域状态。
"""

from .project_agents import ProjectAgentCreateDTO

__all__ = ["ProjectAgentCreateDTO"]
