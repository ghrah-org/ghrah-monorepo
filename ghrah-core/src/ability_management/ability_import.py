"""Core 安装入口的流式会话与包提交的兼容构造入口。"""

from pathlib import Path

from adapters.ability.importing import (
    AbilityImportStaging,
    AbilityPackageInstaller,
)
from entity.ability_import import (
    CHUNK_BYTES,
    IMPORT_ACTIONS,
    IMPORT_MAX_BYTES,
    MAX_PENDING_UPLOADS,
    UPLOAD_TTL_SECONDS,
)
from legacy.ability.package.library import AbilityLibrary
from legacy.core import Core
from legacy.mcp.runtime import McpTools
from service.ability.importing import AbilityImportService


class AbilityImport(AbilityImportService):
    """按旧构造签名组装上传暂存与包安装适配器。"""

    def __init__(
        self,
        core: Core,
        library: AbilityLibrary,
        root: Path | None,
        staging: Path,
        mcp: McpTools | None,
    ) -> None:
        """把 Core、能力库、数据目录和 MCP 运行时翻译为导入端口。"""
        super().__init__(
            AbilityImportStaging(staging),
            AbilityPackageInstaller(core, library, mcp),
            root,
        )


__all__ = [
    "CHUNK_BYTES",
    "IMPORT_ACTIONS",
    "IMPORT_MAX_BYTES",
    "MAX_PENDING_UPLOADS",
    "UPLOAD_TTL_SECONDS",
    "AbilityImport",
]
