# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""能力域管理面 Subject unit：REST ``/api/v1`` 的传输适配。

边界：本 unit 只做 HTTP 形态适配、身份注入、DTO 组合与错误映射；授权事实
仍只经 ``AbilityAccessStore`` 的 operator API 写入，运行期不重算模板，也不
提供执行旁路。WS 面不新增命令，变更通过 ``ABILITY_TREE_CHANGED`` 事件通知
观察端重读。
"""

from __future__ import annotations

import hmac
import importlib.util
import logging
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, File, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from ghrah.protocol.ability_control import (
    AbilityApiFeatures,
    AbilityApiStatus,
    AbilityMcpDraftProbeRequest,
    AbilityMcpDraftProbeView,
    AbilityMcpInstallRequest,
    AbilityMcpInstallView,
    AbilityMcpProbeRequest,
)
from ghrah.protocol.ability_tree import (
    BindToolRequest,
    GrantAbilityRequest,
    RevokeAbilityRequest,
    UnbindToolRequest,
)
from ghrah.protocol.enums import EventType
from ghrah.protocol.errors import ApiError
from pydantic import ValidationError

from ghrah.subject.config import SubjectConfig
from ghrah.subject.runtime.service_keys import (
    CORE_CATALOG_SERVICE,
    CORE_PORT_SERVICE,
    OBSERVER_ENDPOINT,
    OBSERVER_EVENT_BUS,
    PROJECT_MANAGER,
    PROJECT_STORE,
)
from ghrah.subject.unit.base import RouteSpec, SubjectUnit, UnitMeta

__all__ = [
    "AbilityApiError",
    "AbilityControlUnit",
    "build_ability_control_router",
    "register_ability_control_error_handlers",
]

logger = logging.getLogger(__name__)

_ERROR_STATUS: dict[str, int] = {
    "invalid_request": 400,
    "invalid_change": 400,
    "access_denied": 403,
    "not_found": 404,
    "conflict": 409,
    "unavailable": 503,
    "capability_unavailable": 503,
    "internal": 500,
    "too_large": 413,
    "unsupported_archive": 415,
    "invalid_package": 422,
    "probe_failed": 422,
    "server_conflict": 409,
    "install_failed": 500,
    "rollback_failed": 500,
}

#: Core 的 ``ProblemCode`` → 本单元的 HTTP 错误码（保持既有状态码语义）。
PROBLEM_TO_HTTP: dict[str, str] = {
    "NOT_FOUND": "not_found",
    "FAILED_PRECONDITION": "conflict",
    "INVALID_ARGUMENT": "invalid_request",
    "UNAUTHENTICATED": "access_denied",
    "PERMISSION_DENIED": "access_denied",
    "UNIMPLEMENTED": "capability_unavailable",
    "UNAVAILABLE": "unavailable",
    "INTERNAL": "internal",
    "TOO_LARGE": "too_large",
    "UNSUPPORTED_FORMAT": "unsupported_archive",
    "INVALID_PACKAGE": "invalid_package",
    "CONFLICT": "conflict",
}

_ARCHIVE_SUFFIXES = frozenset({".zip"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


class AbilityApiError(Exception):
    """管理面可映射错误；detail 在 409 时携带最新 revision/view。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        detail: dict[str, Any] | None = None,
        status: int | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.detail = detail
        self.status = status if status is not None else _ERROR_STATUS.get(code, 500)
        super().__init__(message)


def _jsonable(model: Any) -> Any:
    """把协议模型转成可 JSON 化的字典。"""
    return model.model_dump(mode="json")


def _serializable_validation_errors(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pydantic 错误 → 可 JSON 化的列表。

    ``model_validator`` 抛 ``ValueError`` 时，Pydantic 会把异常对象放进
    ``ctx``；直接塞进 JSONResponse 会 ``TypeError``。错误体只需要
    ``type/loc/msg/input``，去掉 ``ctx`` 即可。
    """
    return [{key: value for key, value in error.items() if key != "ctx"} for error in errors]


def _is_loopback(request: Request) -> bool:
    client = request.client
    if client is None:
        return False
    host = client.host
    return host in _LOOPBACK_HOSTS or host.startswith("127.")


def _authorized(request: Request, config: SubjectConfig) -> bool:
    if _is_loopback(request):
        return True
    token = config.observer_http_api_token
    header = request.headers.get("authorization", "")
    if not token or not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header[len("Bearer ") :], token)


def _mcp_probe_ready() -> bool:
    """检查可选的 MCP SDK 是否可用。"""
    try:
        return importlib.util.find_spec("mcp") is not None
    except ImportError, ValueError:
        return False


def build_ability_control_router(
    *,
    config: SubjectConfig,
    project_store: Any,
    core_ports: Any = None,
    catalog: Any = None,
    event_bus: Any = None,
    project_lock: Callable[[str], AbstractAsyncContextManager[object]] | None = None,
) -> APIRouter:
    """构造管理面路由。

    本单元只做 HTTP 形状与鉴权，**全部业务都走 Core 能力端口**——
    装配逻辑（能力树、管理总览、内容读取、授权写入）都在 Core 内。
    """
    router = APIRouter(prefix="/api/v1")
    enabled = config.observer_http_api_enabled
    source = config.ability_source if config.ability_source in {"builtin", "legacy"} else "legacy"
    ready = enabled and source == "builtin"

    async def _ensure_enabled() -> None:
        if enabled:
            return
        raise AbilityApiError(
            "capability_unavailable",
            "观测端能力管理面未启用（observer_http_api_enabled=false）",
        )

    async def _ensure_catalog() -> None:
        await _ensure_enabled()
        if source != "builtin":
            raise AbilityApiError(
                "capability_unavailable",
                "能力来源不是 builtin，目录与实例读面不可用",
                detail={"legacy_deprecated": source == "legacy"},
            )

    def _authorize(request: Request) -> None:
        if not _authorized(request, config):
            raise AbilityApiError("access_denied", "非回环请求需要有效 Bearer token")

    async def _port(request: Request, project_id: str, *, writing_agent: str = "") -> Any:
        _authorize(request)
        project = await project_store.get(project_id)
        if project is None:
            raise AbilityApiError("not_found", f"项目不存在：{project_id}")
        if writing_agent and project.find_deletion(agent_id=writing_agent) is not None:
            raise AbilityApiError("not_found", f"Agent {writing_agent} 正在删除")
        if core_ports is None:
            raise AbilityApiError(
                "capability_unavailable",
                "Core 能力端口不可用（未装配 core.port 服务）",
            )
        return core_ports.for_project(project_id)

    @asynccontextmanager
    async def _agent_write_port(
        request: Request, project_id: str, agent_id: str
    ) -> AsyncIterator[Any]:
        _authorize(request)
        guard = project_lock(project_id) if project_lock is not None else nullcontext()
        async with guard:
            yield await _port(request, project_id, writing_agent=agent_id)

    def _catalog() -> Any:
        """无作用域的全局目录端口；未装配时明确拒绝。"""
        if catalog is None:
            raise AbilityApiError(
                "capability_unavailable",
                "Core 目录端口不可用（未装配 core.catalog 服务）",
            )
        return catalog

    async def _call(awaitable: Any) -> Any:
        """把 Core 的 ApiError 转成 HTTP 形状的错误（保持既有状态码语义）。"""
        try:
            return await awaitable
        except ApiError as error:
            problem = error.problem
            raw = getattr(problem.code, "value", str(problem.code))
            if problem.details and problem.details.get("reason") == "definition_not_mcp":
                raise AbilityApiError(
                    "invalid_change", problem.detail, detail=problem.details, status=409
                ) from error
            code = PROBLEM_TO_HTTP.get(str(raw), "internal")
            raise AbilityApiError(
                code,
                problem.detail or code,
                detail=problem.details or None,
            ) from error

    async def _publish_tree(project_id: str, agent_id: str, revision: int, reason: str) -> None:
        try:
            await event_bus.publish(
                EventType.ABILITY_TREE_CHANGED.value,
                {
                    "project_id": project_id,
                    "agent_id": agent_id,
                    "revision": revision,
                    "reason": reason,
                    "resource": f"/scheme/agent/{agent_id}",
                },
            )
        except Exception:  # pragma: no cover - 事件只是失效信号，不阻断写入
            logger.warning("ability tree change event publish failed", exc_info=True)

    async def _publish_package(result: dict[str, Any]) -> None:
        """导入成功后发失效信号，观察端据此重读列表。"""
        if event_bus is None:
            return
        try:
            await event_bus.publish(
                EventType.ABILITY_PACKAGE_CHANGED.value,
                {
                    "namespace": result.get("namespace"),
                    "name": result.get("name"),
                    "version": result.get("version"),
                    "reason": "package_import",
                },
            )
        except Exception:  # pragma: no cover - 事件只是失效信号，不阻断结果
            logger.warning("ability package change event publish failed", exc_info=True)

    @router.get("/abilities/status")
    async def status() -> dict[str, Any]:
        """管理面可用性：能力来源 × 本进程启用开关。"""
        reason = ""
        if not enabled:
            reason = "观测端能力管理面未启用（observer_http_api_enabled=false）"
        elif source != "builtin":
            reason = "能力来源不是 builtin，目录与实例读面不可用"
        features = AbilityApiFeatures(
            tree=ready,
            grants_write=ready,
            versions_read=ready,
            versions_write=False,
            packages_read=ready,
            packages_install=ready and catalog is not None and config.ability_packages_install,
            mcp_probe=ready and catalog is not None and _mcp_probe_ready(),
            surface_write=False,
        )
        payload = AbilityApiStatus(
            ability_source=source,  # type: ignore[arg-type]
            legacy_deprecated=source == "legacy",
            operator="deployment" if enabled else None,
            features=features,
            reason=reason,
        )
        return _jsonable(payload)

    @router.get("/projects/{project_id}/agents/{agent_id}/ability-tree")
    async def _tree(
        project_id: str,
        agent_id: str,
        request: Request,
        _: None = Depends(_ensure_enabled),
    ) -> dict[str, Any]:
        port = await _port(request, project_id)
        return _jsonable(await _call(port.abilities.tree(agent_id=agent_id)))

    @router.get("/projects/{project_id}/agents/{agent_id}/ability-admin")
    async def _admin(
        project_id: str,
        agent_id: str,
        request: Request,
        changes_limit: int = Query(default=0, ge=0, le=1000),
        _: None = Depends(_ensure_enabled),
    ) -> dict[str, Any]:
        del changes_limit
        port = await _port(request, project_id)
        return _jsonable(await _call(port.abilities.admin(agent_id=agent_id)))

    @router.get("/projects/{project_id}/agents/{agent_id}/ability-changes")
    async def _changes(
        project_id: str,
        agent_id: str,
        request: Request,
        after_seq: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=1000),
        _: None = Depends(_ensure_enabled),
    ) -> dict[str, Any]:
        del agent_id
        port = await _port(request, project_id)
        page = await _call(port.abilities.changes(after_seq=after_seq, limit=limit))
        return _jsonable(page)

    @router.get(
        "/projects/{project_id}/agents/{agent_id}/ability-tree/abilities/"
        "{alias}/content/{member:path}"
    )
    async def _content(
        project_id: str,
        agent_id: str,
        alias: str,
        member: str,
        request: Request,
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=65536, ge=1, le=65536),
        _: None = Depends(_ensure_enabled),
    ) -> dict[str, Any]:
        port = await _port(request, project_id)
        result = await _call(
            port.abilities.content(
                agent_id=agent_id,
                alias=alias,
                member=member,
                offset=offset,
                limit=limit,
            )
        )
        return _jsonable(result)

    async def _body(request: Request) -> dict[str, Any]:
        try:
            raw = await request.json()
        except Exception as error:
            raise AbilityApiError("invalid_request", "请求体必须是 JSON") from error
        if not isinstance(raw, dict):
            raise AbilityApiError("invalid_request", "请求体必须是 JSON 对象")
        return raw

    async def _after_write(
        project_id: str, agent_id: str, result: Any, reason: str
    ) -> dict[str, Any]:
        await _publish_tree(project_id, agent_id, result.revision, reason)
        return _jsonable(result)

    @router.put("/projects/{project_id}/agents/{agent_id}/ability-tree/grants/{alias}")
    async def _put_grant(
        project_id: str,
        agent_id: str,
        alias: str,
        request: Request,
        _: None = Depends(_ensure_enabled),
    ) -> dict[str, Any]:
        _authorize(request)
        payload = await _body(request)
        try:
            change = GrantAbilityRequest.model_validate(payload)
        except ValidationError as error:
            raise AbilityApiError(
                "invalid_request",
                "授权请求不合法",
                detail={"errors": error.errors(include_url=False)},
            ) from error
        if change.alias != alias:
            raise AbilityApiError("invalid_request", "路径 alias 与请求体不一致")
        async with _agent_write_port(request, project_id, agent_id) as port:
            result = await _call(port.abilities.grant(agent_id=agent_id, change=change))
        return await _after_write(project_id, agent_id, result, "grant")

    @router.delete("/projects/{project_id}/agents/{agent_id}/ability-tree/grants/{alias}")
    async def _delete_grant(
        project_id: str,
        agent_id: str,
        alias: str,
        request: Request,
        expected_revision: int = Query(ge=0),
        members: list[str] | None = Query(default=None),
        _: None = Depends(_ensure_enabled),
    ) -> dict[str, Any]:
        change = RevokeAbilityRequest(
            alias=alias, expected_revision=expected_revision, members=members
        )
        async with _agent_write_port(request, project_id, agent_id) as port:
            result = await _call(port.abilities.revoke(agent_id=agent_id, change=change))
        return await _after_write(project_id, agent_id, result, "revoke")

    @router.put("/projects/{project_id}/agents/{agent_id}/ability-tree/tools/{tool_name}")
    async def _put_tool(
        project_id: str,
        agent_id: str,
        tool_name: str,
        request: Request,
        _: None = Depends(_ensure_enabled),
    ) -> dict[str, Any]:
        _authorize(request)
        payload = await _body(request)
        try:
            change = BindToolRequest.model_validate(payload)
        except ValidationError as error:
            raise AbilityApiError(
                "invalid_request",
                "工具绑定请求不合法",
                detail={"errors": error.errors(include_url=False)},
            ) from error
        if change.tool_name != tool_name:
            raise AbilityApiError("invalid_request", "路径工具名与请求体不一致")
        async with _agent_write_port(request, project_id, agent_id) as port:
            result = await _call(port.abilities.enable_tool(agent_id=agent_id, change=change))
        return await _after_write(project_id, agent_id, result, "bind_tool")

    @router.delete("/projects/{project_id}/agents/{agent_id}/ability-tree/tools/{tool_name}")
    async def _delete_tool(
        project_id: str,
        agent_id: str,
        tool_name: str,
        request: Request,
        expected_revision: int = Query(ge=0),
        _: None = Depends(_ensure_enabled),
    ) -> dict[str, Any]:
        change = UnbindToolRequest(tool_name=tool_name, expected_revision=expected_revision)
        async with _agent_write_port(request, project_id, agent_id) as port:
            result = await _call(port.abilities.disable_tool(agent_id=agent_id, change=change))
        return await _after_write(project_id, agent_id, result, "unbind_tool")

    @router.get("/ability-packages")
    async def _packages(_: None = Depends(_ensure_catalog)) -> dict[str, Any]:
        return _jsonable(await _call(_catalog().packages()))

    @router.get("/ability-packages/{namespace}/{name}")
    async def _package_detail(
        namespace: str,
        name: str,
        _: None = Depends(_ensure_catalog),
    ) -> dict[str, Any]:
        view = await _call(_catalog().package_detail(namespace=namespace, name=name))
        return _jsonable(view)

    @router.get("/ability-packages/{namespace}/{name}/versions/{version}")
    async def _package_version_profile(
        namespace: str, name: str, version: str, _: None = Depends(_ensure_catalog)
    ) -> dict[str, Any]:
        profile = await _call(
            _catalog().package_version_profile(namespace=namespace, name=name, version=version)
        )
        return _jsonable(profile)

    @router.post("/ability-packages/{namespace}/{name}/versions/{version}/mcp/probe")
    async def _package_mcp_probe(
        namespace: str,
        name: str,
        version: str,
        body: AbilityMcpProbeRequest,
        request: Request,
        _: None = Depends(_ensure_catalog),
    ) -> dict[str, Any]:
        if not _authorized(request, config):
            raise AbilityApiError("access_denied", "非回环请求需要有效 Bearer token")
        if not _mcp_probe_ready():
            raise AbilityApiError("capability_unavailable", "MCP 探测未启用：缺少 MCP SDK")
        view = await _call(
            _catalog().package_mcp_probe(
                namespace=namespace, name=name, version=version, request=body
            )
        )
        return _jsonable(view)

    @router.post("/agentconf/mcp/probe", response_model=AbilityMcpDraftProbeView)
    async def _draft_mcp_probe(
        body: AbilityMcpDraftProbeRequest,
        request: Request,
        _: None = Depends(_ensure_catalog),
    ) -> AbilityMcpDraftProbeView:
        """草稿探测：不写 agentconf、不安装，只验证端点并取 tools。"""
        if not _authorized(request, config):
            raise AbilityApiError("access_denied", "非回环请求需要有效 Bearer token")
        if not _mcp_probe_ready():
            raise AbilityApiError("capability_unavailable", "MCP 探测未启用：缺少 MCP SDK")
        return await _call(_catalog().mcp_draft_probe(body))

    @router.post("/ability-packages/mcp/install", response_model=AbilityMcpInstallView)
    async def _install_mcp(
        body: AbilityMcpInstallRequest,
        request: Request,
        _: None = Depends(_ensure_catalog),
    ) -> AbilityMcpInstallView:
        """由选中工具安装 MCP Ability；先验证，后保存 agentconf，再安装。"""
        if not _authorized(request, config):
            raise AbilityApiError("access_denied", "非回环请求需要有效 Bearer token")
        if not config.ability_packages_install:
            raise AbilityApiError("capability_unavailable", "能力包安装未启用")
        if not _mcp_probe_ready():
            raise AbilityApiError("capability_unavailable", "MCP 探测未启用：缺少 MCP SDK")
        view = await _call(_catalog().mcp_install(body))
        await _publish_package(
            {"namespace": "mcp", "name": body.ability.name, "version": view.version}
        )
        return view

    @router.get("/projects/{project_id}/ability-instances")
    async def _instances(
        project_id: str,
        request: Request,
        _: None = Depends(_ensure_catalog),
    ) -> dict[str, Any]:
        port = await _port(request, project_id)
        return _jsonable(await _call(port.abilities.instances()))

    @router.get("/ability-package-groups")
    async def _package_groups(_: None = Depends(_ensure_catalog)) -> dict[str, Any]:
        return _jsonable(await _call(_catalog().package_groups()))

    @router.get("/projects/{project_id}/ability-package-groups")
    async def _project_package_groups(
        project_id: str,
        request: Request,
        _: None = Depends(_ensure_catalog),
    ) -> dict[str, Any]:
        port = await _port(request, project_id)
        return _jsonable(await _call(port.abilities.package_groups()))

    @router.get("/projects/{project_id}/agents/{agent_id}/ability-package-groups")
    async def _agent_package_groups(
        project_id: str,
        agent_id: str,
        request: Request,
        _: None = Depends(_ensure_catalog),
    ) -> dict[str, Any]:
        port = await _port(request, project_id)
        return _jsonable(await _call(port.abilities.package_groups(agent_id=agent_id)))

    @router.post("/ability-packages/{namespace}/{name}/versions/{version}/verify")
    @router.delete("/ability-packages/{namespace}/{name}/versions/{version}")
    @router.post("/projects/{project_id}/ability-instances/{instance_id}/select")
    async def _closed_write(
        namespace: str = "",
        name: str = "",
        version: str = "",
        project_id: str = "",
        instance_id: str = "",
        _: None = Depends(_ensure_catalog),
    ) -> None:
        del namespace, name, version, project_id, instance_id
        raise AbilityApiError("capability_unavailable", "该写入尚未开放")

    @router.post("/ability-packages/import")
    async def _import_package(
        request: Request,
        file: UploadFile = File(...),
        _: None = Depends(_ensure_catalog),
    ) -> dict[str, Any]:
        """导入上传的能力包归档。

        上传字节流式落盘（内存不随文件变大），解包、格式校验、安装与安装记录
        全部在 Core；本单元只做鉴权、体积上限、扩展名快筛与错误映射。

        **鉴权必须先于安装**：Core 的安装期 ABI 预检会在 Subject 进程内
        ``exec`` 上传包里的 operation 源码，因此本端点和同文件其它写面一样
        先过 :func:`_authorized`——非回环请求必须带有效 Bearer token，回环
        请求放行。上传安装只应开放给受信操作者。
        """
        if not _authorized(request, config):
            raise AbilityApiError("access_denied", "非回环请求需要有效 Bearer token")
        if not config.ability_packages_install:
            raise AbilityApiError("capability_unavailable", "能力包导入未启用")
        source_name = file.filename or "package.zip"
        suffix = Path(source_name).suffix.lower()
        if suffix not in _ARCHIVE_SUFFIXES:
            raise AbilityApiError("unsupported_archive", "只支持 zip 归档")
        limit = max(1, int(config.ability_upload_max_bytes))
        spool = tempfile.NamedTemporaryFile(
            prefix="ghrah-ability-upload-", suffix=suffix, delete=False
        )
        target = Path(spool.name)
        total = 0
        try:
            while chunk := await file.read(1 << 20):
                total += len(chunk)
                if total > limit:
                    raise AbilityApiError("too_large", f"上传文件超过上限（{limit} 字节）")
                spool.write(chunk)
        except BaseException:
            spool.close()
            target.unlink(missing_ok=True)
            raise
        finally:
            spool.close()
        try:
            result = await _call(
                _catalog().package_import(archive_path=str(target), source_name=source_name)
            )
        finally:
            target.unlink(missing_ok=True)
        payload = _jsonable(result)
        await _publish_package(payload)
        return payload

    return router


def register_ability_control_error_handlers(app: FastAPI) -> None:
    """注册管理面错误映射；不改既有 WS 路由行为。"""

    async def _api_error(_request: Request, exc: AbilityApiError) -> JSONResponse:
        payload: dict[str, Any] = {
            "error": {"code": exc.code, "message": exc.message, "detail": exc.detail}
        }
        return JSONResponse(status_code=exc.status, content=payload)

    async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        payload = {
            "error": {
                "code": "invalid_request",
                "message": "请求参数不合法",
                "detail": {"errors": _serializable_validation_errors(exc.errors())},
            }
        }
        return JSONResponse(status_code=400, content=payload)

    app.add_exception_handler(AbilityApiError, _api_error)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _validation_error)  # type: ignore[arg-type]


class AbilityControlUnit(SubjectUnit):
    """管理面 unit：始终挂载，``/abilities/status`` 始终可达，其余端点受开关约束。"""

    def __init__(self, config: SubjectConfig) -> None:
        self._config = config
        self._ctx: Any | None = None
        self._router: APIRouter | None = None
        self._meta = UnitMeta(
            name="ability_control",
            requires=frozenset(
                {
                    OBSERVER_ENDPOINT,
                    CORE_PORT_SERVICE,
                    CORE_CATALOG_SERVICE,
                    PROJECT_STORE,
                    OBSERVER_EVENT_BUS,
                    PROJECT_MANAGER,
                }
            ),
            routes=RouteSpec(),
        )

    @property
    def meta(self) -> UnitMeta:
        return self._meta

    @property
    def router(self) -> APIRouter:
        if self._router is None:
            raise RuntimeError("AbilityControlUnit has not been initialized.")
        return self._router

    async def init(self, ctx: Any) -> None:
        self._ctx = ctx
        endpoint = ctx.get(OBSERVER_ENDPOINT.name)
        app: FastAPI = endpoint.app
        project_store = ctx.get(PROJECT_STORE.name)
        core_ports = ctx.get(CORE_PORT_SERVICE.name)
        catalog = ctx.get(CORE_CATALOG_SERVICE.name)
        event_bus = ctx.get(OBSERVER_EVENT_BUS.name)
        projects = ctx.get(PROJECT_MANAGER.name)
        router = build_ability_control_router(
            config=self._config,
            project_store=project_store,
            core_ports=core_ports,
            catalog=catalog,
            event_bus=event_bus,
            project_lock=projects.lifecycle_lock,
        )
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(self._config.observer_cors_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            # X-Filename（附件上传文件名）、Range（分段读取）会触发预检；
            # Content-Range/Accept-Ranges/Content-Disposition 供客户端读取。
            allow_headers=["Authorization", "Content-Type", "Accept", "X-Filename", "Range"],
            expose_headers=["Content-Range", "Accept-Ranges", "Content-Disposition"],
        )
        register_ability_control_error_handlers(app)
        app.include_router(router)
        from ghrah.subject.units.project import build_project_shell_allow_router

        app.include_router(
            build_project_shell_allow_router(
                config=self._config, store=project_store, catalog=catalog
            )
        )
        self._router = router
        logger.info(
            "ability control REST mounted (enabled=%s, ability_source=%s)",
            self._config.observer_http_api_enabled,
            self._config.ability_source,
        )

    async def stop(self) -> None:
        self._ctx = None
