"""核验能力包导入状态机、端口适配及旧导入入口的语义保持。"""

import asyncio
import base64
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from ghrah_core.ability_management.ability_import import (
    IMPORT_ACTIONS,
    IMPORT_MAX_BYTES,
    AbilityImport,
)
from ghrah_core.adapters.ability import AbilityImportStaging, AbilityPackageInstaller
from ghrah_core.adapters.ability import importing as adapter
from ghrah_core.entity.ability_import import (
    CHUNK_BYTES,
    MAX_PENDING_UPLOADS,
    UPLOAD_TTL_SECONDS,
    PreparedPackage,
    StagedArchive,
)
from ghrah_core.legacy.ability.package.import_mcp import McpDeclaration
from ghrah_core.legacy.errors import CoreError
from ghrah_core.service.ability import AbilityImportService
from ghrah_kernel.provider import ProviderFault, ProviderResult


class _Staging:
    """在内存记录暂存目录的创建、追加与回收。"""

    def __init__(self) -> None:
        """初始化空的上传记录。"""
        self.created: list[StagedArchive] = []
        self.appended: dict[str, bytearray] = {}
        self.discarded: list[str] = []
        self.closed = 0

    def create(self, token: str, filename: str) -> StagedArchive:
        """为令牌创建内存归档并记录。"""
        staged = StagedArchive(token, filename, f"mem://{token}", f"mem://{token}/work")
        self.created.append(staged)
        self.appended[token] = bytearray()
        return staged

    def append(self, archive: StagedArchive, data: bytes) -> None:
        """追加字节到内存归档。"""
        self.appended[archive.token].extend(data)

    def discard(self, archive: StagedArchive) -> None:
        """记录回收并丢弃内存数据。"""
        self.discarded.append(archive.token)
        self.appended.pop(archive.token, None)

    def close(self) -> None:
        """记录停机回收。"""
        self.closed += 1


class _Packages:
    """模拟包准备、摘要查询、安装与刷新并可注入故障。"""

    def __init__(self) -> None:
        """初始化默认的成功路径。"""
        self.prepared = PreparedPackage("ghrah.demo", "1.0.0", "sha256:abc", {"artifact": 1})
        self.pinned: dict[tuple[str, str], str] = {}
        self.install_result = {"already_installed": False, "package": "ghrah.demo"}
        self.prepare_error: Exception | None = None
        self.install_error: Exception | None = None
        self.reload_error: Exception | None = None
        self.calls: list[tuple] = []
        self.gate: asyncio.Event | None = None
        self.started: asyncio.Event | None = None

    async def prepare(self, archive: StagedArchive) -> PreparedPackage:
        """按需等待测试闸门后准备能力包。"""
        self.calls.append(("prepare", archive.token))
        if self.started is not None:
            self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.prepare_error is not None:
            raise self.prepare_error
        return self.prepared

    def version_digest(self, package: str, version: str) -> str | None:
        """返回预置的已登记摘要。"""
        self.calls.append(("digest", package, version))
        return self.pinned.get((package, version))

    def install(self, root: Path, prepared: PreparedPackage) -> dict:
        """记录安装入口并按需抛出存储异常。"""
        self.calls.append(("install", root, prepared))
        if self.install_error is not None:
            raise self.install_error
        return self.install_result

    def reload(self) -> None:
        """记录刷新入口并按需抛出刷新异常。"""
        self.calls.append(("reload",))
        if self.reload_error is not None:
            raise self.reload_error


def _service(root: Path | None, **kwargs) -> tuple[AbilityImportService, _Staging, _Packages]:
    """构造使用假端口与可控时钟的导入服务。"""
    staging = _Staging()
    packages = _Packages()
    clock = kwargs.pop("clock", lambda: 100.0)
    root_path = root if root is not None else None
    return (
        AbilityImportService(staging, packages, root_path, clock=clock, **kwargs),
        staging,
        packages,
    )


async def _begin(service: AbilityImportService, owner: str = "member") -> str:
    """以合法文件名开启一次上传并返回令牌。"""
    outcome = await service.invoke(owner, "import_begin", {"filename": "demo.zip"})
    return outcome.value["upload_id"]


async def _upload(service: AbilityImportService, data: bytes = b"zip") -> str:
    """开启上传并追加一段合法分块。"""
    token = await _begin(service)
    chunk = base64.b64encode(data).decode()
    await service.invoke("member", "import_append", {"upload_id": token, "data": chunk})
    return token


def _chunk(size: int) -> str:
    """生成指定原始字节数的合法 base64 分块。"""
    return base64.b64encode(b"x" * size).decode()


@pytest.mark.asyncio
async def test_status_and_missing_root_fail_explicitly() -> None:
    """未配置安装根时仅查询状态可用，其余上传动作显式报不可用。"""
    root = Path("/srv/core")
    configured, _, _ = _service(root)
    disabled, _, _ = _service(None)

    assert (await configured.invoke(None, IMPORT_ACTIONS[0], {})).value == {
        "enabled": True,
        "max_bytes": IMPORT_MAX_BYTES,
    }
    assert (await disabled.invoke(None, IMPORT_ACTIONS[0], {})).value == {
        "enabled": False,
        "max_bytes": IMPORT_MAX_BYTES,
    }
    for action in IMPORT_ACTIONS[1:]:
        with pytest.raises(CoreError) as caught:
            await disabled.invoke("member", action, {"upload_id": "missing"})
        assert caught.value.code == "PROVIDER_UNAVAILABLE"


@pytest.mark.asyncio
async def test_begin_validates_filename_and_reclaims_expired_uploads() -> None:
    """开启上传拒绝非法文件名，配额已满时清理过期上传后才能继续。"""
    clock = [0.0]
    service, staging, _ = _service(Path("/srv/core"), clock=lambda: clock[0])

    for filename in (
        None,
        "demo.txt",
        "../demo.zip",
        "dir/demo.zip",
        "dir\\demo.zip",
        "demo\n.zip",
        "x" * 177 + ".zip",
    ):
        with pytest.raises(CoreError) as caught:
            await service.invoke("member", "import_begin", {"filename": filename})
        assert caught.value.code == "UNSUPPORTED_ARCHIVE"
    assert staging.created == []

    tokens = [await _begin(service) for _ in range(MAX_PENDING_UPLOADS)]
    assert all(len(token) == 32 for token in tokens)
    with pytest.raises(CoreError) as caught:
        await _begin(service)
    assert caught.value.code == "BUSY"

    clock[0] = UPLOAD_TTL_SECONDS
    fresh = await _begin(service)
    assert fresh not in tokens
    assert sorted(staging.discarded) == sorted(tokens)
    assert len(staging.created) == MAX_PENDING_UPLOADS + 1


@pytest.mark.asyncio
async def test_append_checks_owner_ttl_encoding_and_size_limits() -> None:
    """追加分块校验归属、滑动过期时间、base64 与分块大小。"""
    clock = [0.0]
    service, staging, _ = _service(Path("/srv/core"), clock=lambda: clock[0])
    token = await _begin(service)

    with pytest.raises(CoreError) as caught:
        await service.invoke("intruder", "import_append", {"upload_id": token, "data": "eg=="})
    assert caught.value.code == "NOT_FOUND"

    clock[0] = 500.0
    await service.invoke("member", "import_append", {"upload_id": token, "data": "aGVsbG8="})
    clock[0] = 1000.0
    await service.invoke("member", "import_append", {"upload_id": token, "data": "aGVsbG8="})
    assert bytes(staging.appended[token]) == b"hellohello"

    clock[0] = 1600.0
    with pytest.raises(CoreError) as caught:
        await service.invoke("member", "import_append", {"upload_id": token, "data": "eg=="})
    assert caught.value.code == "NOT_FOUND"

    other = await _begin(service)
    for data, code in (
        (_chunk(CHUNK_BYTES + 1), "TOO_LARGE"),
        ("A" * ((CHUNK_BYTES + 2) // 3 * 4 + 1), "TOO_LARGE"),
        ("!!!!", "INVALID_ARGUMENT"),
    ):
        with pytest.raises(CoreError) as caught:
            await service.invoke("member", "import_append", {"upload_id": other, "data": data})
        assert caught.value.code == code
    assert bytes(staging.appended[other]) == b""


@pytest.mark.asyncio
async def test_abort_removes_upload_and_close_releases_staging() -> None:
    """中止上传后不可再次访问，停机关闭暂存端口。"""
    service, staging, _ = _service(Path("/srv/core"))
    token = await _begin(service)

    outcome = await service.invoke("member", "import_abort", {"upload_id": token})
    assert outcome == ProviderResult({}, "NO_EFFECT")
    assert staging.discarded == [token]
    with pytest.raises(CoreError) as caught:
        await service.invoke("member", "import_abort", {"upload_id": token})
    assert caught.value.code == "NOT_FOUND"

    service.close()
    assert staging.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("already_installed", [False, True])
async def test_finish_installs_reloads_and_reports_changed_effect(
    already_installed: bool,
) -> None:
    """提交成功按是否已安装报告效果，并释放暂存与上传记录。"""
    root = Path("/srv/core")
    staging = _Staging()
    packages = _Packages()
    packages.pinned[("ghrah.demo", "1.0.0")] = packages.prepared.digest
    packages.install_result = {"already_installed": already_installed}
    service = AbilityImportService(staging, packages, root)
    token = await _upload(service)

    outcome = await service.invoke("member", "import_finish", {"upload_id": token})

    assert outcome.value == {"already_installed": already_installed}
    assert outcome.reported_effect == ("NO_EFFECT" if already_installed else "EFFECT_OCCURRED")
    assert [call[0] for call in packages.calls] == ["prepare", "digest", "install", "reload"]
    assert packages.calls[1] == ("digest", "ghrah.demo", "1.0.0")
    assert packages.calls[2] == ("install", root, packages.prepared)
    assert staging.discarded == [token]
    with pytest.raises(CoreError) as caught:
        await service.invoke("member", "import_finish", {"upload_id": token})
    assert caught.value.code == "NOT_FOUND"


@pytest.mark.asyncio
async def test_finish_rejects_digest_conflict_without_installing() -> None:
    """已登记版本摘要不同遭到冲突，不写入安装目录。"""
    staging = _Staging()
    packages = _Packages()
    packages.pinned[("ghrah.demo", "1.0.0")] = "sha256:other"
    service = AbilityImportService(staging, packages, Path("/srv/core"))
    token = await _upload(service)

    with pytest.raises(CoreError) as caught:
        await service.invoke("member", "import_finish", {"upload_id": token})

    assert caught.value.code == "CONFLICT"
    assert [call[0] for call in packages.calls] == ["prepare", "digest"]
    assert staging.discarded == [token]
    with pytest.raises(CoreError) as caught:
        await service.invoke("member", "import_finish", {"upload_id": token})
    assert caught.value.code == "NOT_FOUND"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stage", "exception", "already_installed", "effect"),
    [
        ("install", OSError("disk"), False, "NO_EFFECT"),
        ("reload", OSError("disk"), False, "EFFECT_OCCURRED"),
        ("reload", ValueError("bad"), False, "EFFECT_OCCURRED"),
        ("reload", sqlite3.OperationalError("locked"), True, "NO_EFFECT"),
    ],
)
async def test_finish_maps_storage_failures_to_provider_effects(
    stage: str, exception: Exception, already_installed: bool, effect: str
) -> None:
    """安装失败保持无效果，刷新失败按安装记录是否变化报告效果。"""
    staging = _Staging()
    packages = _Packages()
    packages.install_result = {"already_installed": already_installed}
    if stage == "install":
        packages.install_error = exception
    else:
        packages.reload_error = exception
    service = AbilityImportService(staging, packages, Path("/srv/core"))
    token = await _upload(service)

    with pytest.raises(ProviderFault) as caught:
        await service.invoke("member", "import_finish", {"upload_id": token})

    assert caught.value.code == "STORAGE_UNAVAILABLE"
    assert caught.value.effect == effect
    assert ("reload" in [call[0] for call in packages.calls]) is (stage == "reload")
    assert staging.discarded == [token]


@pytest.mark.asyncio
async def test_prepare_failure_propagates_and_releases_capacity() -> None:
    """解包或 MCP 准备失败时释放上传记录，可立刻重新开启上传。"""
    staging = _Staging()
    packages = _Packages()
    packages.prepare_error = CoreError("MCP_UNAVAILABLE", "Core 未配置 MCP 服务")
    service = AbilityImportService(staging, packages, Path("/srv/core"))
    token = await _upload(service)

    with pytest.raises(CoreError) as caught:
        await service.invoke("member", "import_finish", {"upload_id": token})

    assert caught.value.code == "MCP_UNAVAILABLE"
    assert staging.discarded == [token]
    assert await _begin(service)


@pytest.mark.asyncio
async def test_committing_upload_consumes_capacity_until_finish_settles() -> None:
    """正在提交上传计入配额，完成后立即释放名额。"""
    staging = _Staging()
    packages = _Packages()
    packages.gate = asyncio.Event()
    packages.started = asyncio.Event()
    service = AbilityImportService(staging, packages, Path("/srv/core"))
    committing = await _upload(service)

    task = asyncio.create_task(service.invoke("member", "import_finish", {"upload_id": committing}))
    await asyncio.wait_for(packages.started.wait(), timeout=1)
    pending = [await _begin(service) for _ in range(MAX_PENDING_UPLOADS - 1)]
    with pytest.raises(CoreError) as caught:
        await _begin(service)
    assert caught.value.code == "BUSY"

    packages.gate.set()
    assert (await asyncio.wait_for(task, timeout=1)).reported_effect == "EFFECT_OCCURRED"
    assert pending and await _begin(service)


@pytest.mark.asyncio
async def test_cancelling_finish_waits_for_commit_and_still_cleans_upload() -> None:
    """请求取消提交时等待底层安装与刷新收尾，再传播取消并释放资源。"""
    staging = _Staging()
    packages = _Packages()
    packages.gate = asyncio.Event()
    packages.started = asyncio.Event()
    service = AbilityImportService(staging, packages, Path("/srv/core"))
    token = await _upload(service)

    task = asyncio.create_task(service.invoke("member", "import_finish", {"upload_id": token}))
    await asyncio.wait_for(packages.started.wait(), timeout=1)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()

    packages.gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    names = [call[0] for call in packages.calls]
    assert names == ["prepare", "digest", "install", "reload"]
    assert staging.discarded == [token]
    for _ in range(MAX_PENDING_UPLOADS):
        await _begin(service)
    with pytest.raises(CoreError) as caught:
        await _begin(service)
    assert caught.value.code == "BUSY"


@pytest.mark.asyncio
async def test_package_installer_translates_archive_catalog_and_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """安装器把归档路径、能力身份、摘要查询与刷新转接给旧安装器和能力库。"""
    package = SimpleNamespace(
        definition=SimpleNamespace(
            identity=SimpleNamespace(full_name="ghrah.demo", version="1.0.0")
        ),
        lock=SimpleNamespace(package_digest="sha256:abc"),
    )
    calls: list[tuple] = []

    def prepare_archive(archive, source, filename):
        """记录解包参数并返回非 MCP 准备包。"""
        calls.append(("prepare", archive, source, filename))
        return package

    def install_package(root, artifact):
        """记录安装参数并返回安装结果。"""
        calls.append(("install", root, artifact))
        return {"already_installed": False}

    class _Catalog:
        """记录摘要查询。"""

        def version_digest(self, name: str, version: str) -> str:
            """返回固定摘要并记录包名版本。"""
            calls.append(("digest", name, version))
            return "sha256:abc"

    class _Library:
        """记录目录重载次数。"""

        def __init__(self) -> None:
            """初始化重载计数。"""
            self.reloaded = 0

        def reload(self) -> None:
            """累加重载计数。"""
            self.reloaded += 1

    monkeypatch.setattr(adapter, "prepare_archive", prepare_archive)
    monkeypatch.setattr(adapter, "install_package", install_package)
    core = SimpleNamespace(abilities=SimpleNamespace(catalog=_Catalog()))
    library = _Library()
    installer = AbilityPackageInstaller(core, library, None)
    staged = StagedArchive(
        "tok", "demo.zip", str(tmp_path / "work/archive.zip"), str(tmp_path / "work")
    )

    prepared = await installer.prepare(staged)

    assert prepared == PreparedPackage("ghrah.demo", "1.0.0", "sha256:abc", package)
    assert calls[0] == (
        "prepare",
        tmp_path / "work/archive.zip",
        tmp_path / "work/source",
        "demo.zip",
    )
    assert installer.version_digest("ghrah.demo", "1.0.0") == "sha256:abc"
    assert installer.install(tmp_path, prepared) == {"already_installed": False}
    installer.reload()
    assert calls[1:] == [
        ("digest", "ghrah.demo", "1.0.0"),
        ("install", tmp_path, package),
    ]
    assert library.reloaded == 1


@pytest.mark.asyncio
async def test_package_installer_requires_mcp_runtime_for_declarations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP 声明包在 Core 未配置 MCP 时显式拒绝；配置后使用发现结果准备。"""
    declaration = McpDeclaration(tmp_path, {}, "search", "mcp.zip")
    package = SimpleNamespace(
        definition=SimpleNamespace(
            identity=SimpleNamespace(full_name="mcp.search", version="1.0.0")
        ),
        lock=SimpleNamespace(package_digest="sha256:mcp"),
    )
    monkeypatch.setattr(adapter, "prepare_archive", lambda *args: declaration)
    core = SimpleNamespace(abilities=SimpleNamespace(catalog=None))
    staged = StagedArchive("tok", "mcp.zip", str(tmp_path / "a.zip"), str(tmp_path))

    with pytest.raises(CoreError) as caught:
        await AbilityPackageInstaller(core, None, None).prepare(staged)
    assert caught.value.code == "MCP_UNAVAILABLE"

    calls: list[tuple] = []

    class _Mcp:
        """记录服务发现调用。"""

        async def discover(self, server: str) -> list:
            """记录服务名并返回一个发现工具。"""
            calls.append(("discover", server))
            return [object()]

    def prepare_mcp(got, tools):
        """记录 MCP 准备入参并返回最终包。"""
        calls.append(("prepare_mcp", got, len(tools)))
        return package

    monkeypatch.setattr(adapter, "prepare_mcp", prepare_mcp)

    prepared = await AbilityPackageInstaller(core, None, _Mcp()).prepare(staged)

    assert prepared.package == "mcp.search"
    assert calls == [("discover", "search"), ("prepare_mcp", declaration, 1)]


def test_file_staging_appends_reuses_and_cleans_workdirs(tmp_path: Path) -> None:
    """文件暂存追加分块到归档，回收与停机都删除临时目录。"""
    staging = AbilityImportStaging(tmp_path)
    first = staging.create("one", "demo.zip")
    assert Path(first.archive).parent == Path(first.workdir)
    staging.append(first, b"ab")
    staging.append(first, b"cd")
    assert Path(first.archive).read_bytes() == b"abcd"
    staging.discard(first)
    assert not Path(first.workdir).exists()
    staging.discard(first)

    second = staging.create("two", "other.zip")
    staging.append(second, b"x")
    staging.close()
    assert not Path(second.workdir).exists()
    assert list(tmp_path.iterdir()) == []


def test_compat_import_facade_uses_new_service_and_constants(tmp_path: Path) -> None:
    """旧 AbilityImport 构造入口继承新服务，常量与动作清单保持一致。"""
    assert issubclass(AbilityImport, AbilityImportService)
    service = AbilityImport(None, None, None, tmp_path, None)
    assert isinstance(service, AbilityImportService)
    assert IMPORT_ACTIONS[0] == "catalog_import_status"
    assert IMPORT_ACTIONS[-1] == "import_abort"
