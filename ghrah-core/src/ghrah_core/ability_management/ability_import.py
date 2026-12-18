"""Core 安装入口的流式会话与包提交。"""

import asyncio
import base64
import binascii
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from ghrah_kernel.provider import ProviderFault, ProviderResult

from ghrah_core.legacy.ability.package.import_mcp import McpDeclaration
from ghrah_core.legacy.ability.package.installer import (
    install_package,
    prepare_archive,
    prepare_mcp,
)
from ghrah_core.legacy.ability.package.library import AbilityLibrary
from ghrah_core.legacy.core import Core
from ghrah_core.legacy.errors import CoreError
from ghrah_core.legacy.mcp.runtime import McpTools

IMPORT_MAX_BYTES = 256 << 20
CHUNK_BYTES = 32 << 10
IMPORT_ACTIONS = (
    "catalog_import_status",
    "import_begin",
    "import_append",
    "import_finish",
    "import_abort",
)


@dataclass(slots=True)
class Upload:
    """同一调用实例暂存的一个归档。"""

    owner: str
    filename: str
    directory: TemporaryDirectory
    length: int = 0
    expires: float = 0

    @property
    def archive(self) -> Path:
        """返回当前暂存文件。"""
        return Path(self.directory.name) / "archive.zip"


class AbilityImport:
    """为 Core 暂存受限上传，同一安装根只有一个提交者。"""

    def __init__(
        self,
        core: Core,
        library: AbilityLibrary,
        root: Path | None,
        staging: Path,
        mcp: McpTools | None,
    ) -> None:
        self._core = core
        self._library = library
        self._root = root
        self._staging = staging
        self._mcp = mcp
        self._pending: dict[str, Upload] = {}
        self._committing = 0
        self._lock = asyncio.Lock()

    def close(self) -> None:
        """释放停机时仍未完成的上传。"""
        for upload in self._pending.values():
            upload.directory.cleanup()
        self._pending.clear()

    async def invoke(self, owner: str | None, action: str, args: dict) -> ProviderResult:
        """按当前调用实例与动作处理上传。"""
        if action == "catalog_import_status":
            return ProviderResult(
                {"enabled": self._root is not None, "max_bytes": IMPORT_MAX_BYTES}, "NO_EFFECT"
            )
        if self._root is None:
            raise CoreError("PROVIDER_UNAVAILABLE", "Core 未配置能力安装存储")
        if not owner or not isinstance(args, dict):
            raise CoreError("INVALID_ARGUMENT", "上传参数无效")
        if action == "import_begin":
            return self._begin(owner, args.get("filename"))
        token = args.get("upload_id")
        upload = self._pending.get(token) if isinstance(token, str) else None
        if upload is None or upload.owner != owner or upload.expires <= monotonic():
            raise CoreError("NOT_FOUND", "上传不存在或已过期")
        if action == "import_append":
            return self._append(upload, args.get("data"))
        del self._pending[token]
        if action == "import_abort":
            upload.directory.cleanup()
            return ProviderResult({}, "NO_EFFECT")
        self._committing += 1
        task = asyncio.create_task(self._finish(upload, self._root))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise
        finally:
            self._committing -= 1
            upload.directory.cleanup()

    def _begin(self, owner: str, filename: object) -> ProviderResult:
        for token, entry in list(self._pending.items()):
            if entry.expires <= monotonic():
                entry.directory.cleanup()
                del self._pending[token]
        if len(self._pending) + self._committing >= 4:
            raise CoreError("BUSY", "尚有上传在处理，请稍后重试")
        if (
            not isinstance(filename, str)
            or len(filename) > 180
            or not filename.lower().endswith(".zip")
            or any(not char.isprintable() or char in "/\\" for char in filename)
        ):
            raise CoreError("UNSUPPORTED_ARCHIVE", "请选择 ZIP 文件")
        upload = Upload(owner, filename, TemporaryDirectory(prefix="ability-", dir=self._staging))
        upload.expires = monotonic() + 600
        token = uuid4().hex
        self._pending[token] = upload
        return ProviderResult({"upload_id": token}, "NO_EFFECT")

    def _append(self, upload: Upload, chunk: object) -> ProviderResult:
        if not isinstance(chunk, str) or len(chunk) > (CHUNK_BYTES + 2) // 3 * 4:
            raise CoreError("TOO_LARGE", "上传分块太大")
        try:
            data = base64.b64decode(chunk, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise CoreError("INVALID_ARGUMENT", "上传分块无效") from exc
        if len(data) > CHUNK_BYTES or upload.length + len(data) > IMPORT_MAX_BYTES:
            raise CoreError("TOO_LARGE", "压缩包超过上传上限")
        with upload.archive.open("ab") as output:
            output.write(data)
        upload.length += len(data)
        upload.expires = monotonic() + 600
        return ProviderResult({}, "NO_EFFECT")

    async def _finish(self, upload: Upload, root: Path) -> ProviderResult:
        package = await asyncio.to_thread(
            prepare_archive,
            upload.archive,
            Path(upload.directory.name) / "source",
            upload.filename,
        )
        if isinstance(package, McpDeclaration):
            if self._mcp is None:
                raise CoreError("MCP_UNAVAILABLE", "Core 未配置 MCP 服务")
            package = await asyncio.to_thread(
                prepare_mcp, package, await self._mcp.discover(package.server)
            )
        identity = package.definition.identity
        async with self._lock:
            pinned = self._core.abilities.catalog.version_digest(
                identity.full_name, identity.version
            )
            if pinned is not None and pinned != package.lock.package_digest:
                raise CoreError("CONFLICT", "已登记的版本有不同摘要")
            try:
                result = await asyncio.to_thread(install_package, root, package)
            except OSError as exc:
                raise ProviderFault(
                    "STORAGE_UNAVAILABLE", "无法访问能力安装目录", effect="NO_EFFECT"
                ) from exc
            changed = not result["already_installed"]
            try:
                self._library.reload()
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise ProviderFault(
                    "STORAGE_UNAVAILABLE",
                    "安装记录已写入，目录暂时不可刷新",
                    effect="EFFECT_OCCURRED" if changed else "NO_EFFECT",
                ) from exc
        return ProviderResult(result, "EFFECT_OCCURRED" if changed else "NO_EFFECT")
