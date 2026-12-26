# SPDX-License-Identifier: Apache-2.0
"""固定资产根、文件访问和带摘要的模块名。"""

import asyncio
from hashlib import file_digest
from pathlib import Path

from ..entity.context import RegistryError


class Assets:
    """只在已配置的组件根下定位模块。"""

    def __init__(self, roots: dict[str, Path]) -> None:
        self._roots = {key: root.resolve(strict=True) for key, root in roots.items()}
        if any(not root.is_dir() for root in self._roots.values()):
            raise ValueError("构件产物目录无效")

    def path(self, component: str, module: str) -> Path:
        """每次交付前重新检查模块仍在原根下。"""
        try:
            root = self._roots[component]
            path = (root / module).resolve(strict=True)
            if path.parent == root and path.is_file():
                return path
        except (KeyError, OSError, RuntimeError) as exc:
            raise RegistryError("NOT_FOUND", "构件产物不存在") from exc
        raise RegistryError("NOT_FOUND", "构件产物不存在")

    def inspect_local(self, component: str, module: str) -> str:
        """在启动时为本地静态模块生成同源摘要地址。"""
        path = self.path(component, module)
        try:
            with path.open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
        except OSError as exc:
            raise RegistryError("NOT_FOUND", "构件产物不可读") from exc
        return f"{path.stem}-{digest}{path.suffix}"

    async def inspect(self, component: str, module: str) -> str:
        """将文件读取与摘要计算移出事件循环。"""
        return await asyncio.to_thread(self.inspect_local, component, module)
