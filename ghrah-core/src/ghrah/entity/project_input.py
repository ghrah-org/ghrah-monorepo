"""模型输入共享内存映射动作的路由输入 DTO。"""

from dataclasses import dataclass
from typing import Any

from ghrah.entity.common import DTO


@dataclass(frozen=True, slots=True)
class ProjectModelInputDTO(DTO):
    """按一次性许可把模型输入快照写入共享映射窗口的请求输入。"""

    arguments: Any
    offset: int
    target: memoryview
