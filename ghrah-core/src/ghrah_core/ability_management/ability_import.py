"""Core 安装入口的流式会话与包提交的兼容构造入口。"""

from pathlib import Path

from ghrah_core.adapters.ability.importing import (
    AbilityImportStaging,
    AbilityPackageInstaller,
)
from ghrah_core.entity.ability_import import (
    CHUNK_BYTES,
    IMPORT_ACTIONS,
    IMPORT_MAX_BYTES,
    MAX_PENDING_UPLOADS,
    UPLOAD_TTL_SECONDS,
)
from ghrah_core.legacy.ability.package.library import AbilityLibrary
from ghrah_core.legacy.core import Core
from ghrah_core.legacy.mcp.runtime import McpTools
from ghrah_core.service.ability.importing import AbilityImportService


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
