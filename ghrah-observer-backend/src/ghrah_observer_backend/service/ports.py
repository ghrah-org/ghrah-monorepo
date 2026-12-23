# SPDX-License-Identifier: Apache-2.0
"""登记所需的外部能力。服务层只保存精确发布编号。"""

from typing import Protocol


class Artifacts(Protocol):
    """对核定构件的制品做检查并给出带摘要的文件名。"""

    async def inspect(self, component: str, module: str) -> str:
        """文件缺失时以登记错误拒绝。"""
        ...


class Targets(Protocol):
    """按发布独占目标，细节由运行期适配器管理。"""

    async def prepare(self, publication: str, target: str, actions: tuple[str, ...]) -> str:
        """准备候选，返回目标实际所在的域。"""
        ...

    async def retire(self, publication: str) -> None:
        """停止新借用并回收候选或已撤回的发布。"""
        ...
