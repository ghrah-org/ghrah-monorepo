"""能力包上传与导入的中性常量、暂存句柄和准备结果。"""

from dataclasses import dataclass
from typing import Any

IMPORT_MAX_BYTES = 256 << 20
CHUNK_BYTES = 32 << 10
UPLOAD_TTL_SECONDS = 600.0
MAX_PENDING_UPLOADS = 4
IMPORT_ACTIONS = (
    "catalog_import_status",
    "import_begin",
    "import_append",
    "import_finish",
    "import_abort",
)


@dataclass(frozen=True, slots=True)
class StagedArchive:
    """一次受限上传在适配器内的暂存位置。"""

    token: str
    filename: str
    archive: str
    workdir: str


@dataclass(frozen=True, slots=True)
class PreparedPackage:
    """已解包、必要时完成 MCP 准备、等待提交的能力包。"""

    package: str
    version: str
    digest: str
    artifact: Any


__all__ = [
    "CHUNK_BYTES",
    "IMPORT_ACTIONS",
    "IMPORT_MAX_BYTES",
    "MAX_PENDING_UPLOADS",
    "UPLOAD_TTL_SECONDS",
    "PreparedPackage",
    "StagedArchive",
]
