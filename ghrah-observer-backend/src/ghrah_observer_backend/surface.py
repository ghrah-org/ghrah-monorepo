# SPDX-License-Identifier: Apache-2.0
"""图形实体的共享身份，不依赖窗口、应用或宿主视图。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Surface:
    """一次图形实体的独立身份及其精确发布来源。"""

    id: str
    publication: str

    def __post_init__(self) -> None:
        if not self.id or not self.publication:
            raise ValueError("图形实体的引用和发布来源不能为空")
