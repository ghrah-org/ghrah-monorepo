# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""在 Observer 进程内运行独立业务应用，并提供同源 HTTP 边界。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout, web

_LOGGER = logging.getLogger(__name__)
_MOUNTS = {"evolution": "/api/v1/evolution", "quality": "/api/v1/quality"}


def _dumps(payload: Any) -> str:
    """序列化 JSON 时保留中文原文，不输出 ASCII 转义码点。"""
    return json.dumps(payload, ensure_ascii=False)


def _json_response(payload: Any, *, status: int = 200) -> web.Response:
    """返回以 UTF-8 原文承载中文消息的 JSON 响应。"""
    return web.json_response(payload, status=status, dumps=_dumps)


@dataclass(slots=True)
class _Runtime:
    name: str
    server: Any
    task: asyncio.Task
    app: Any


class EmbeddedModules:
    """启动配置声明的原生模块，并把浏览器请求转发到各自应用。"""

    def __init__(self, config: dict[str, dict[str, Any]], *, caller: Any = None) -> None:
        self.config = config
        self.caller = caller
        self.runtimes: dict[str, _Runtime] = {}
        self.public_url: str | None = None

    def asset_roots(self) -> dict[str, Path]:
        """返回本地贡献模块的静态目录。"""
        return {
            name: Path(item["assets_dir"]).resolve(strict=True)
            for name, item in self.config.items()
            if item.get("enabled", True)
        }

    async def start(self) -> None:
        """依次启动已启用的原生模块并等待 HTTP 就绪。"""
        for name in sorted(self.config):
            item = self.config[name]
            if not item.get("enabled", True):
                continue
            try:
                app = self._build(name, item)
                import uvicorn

                config = uvicorn.Config(
                    app,
                    host="127.0.0.1",
                    port=0,
                    log_level="warning",
                    access_log=False,
                    lifespan="on",
                    ws="none",
                )
                server = uvicorn.Server(config)
                server.install_signal_handlers = lambda: None
                task = asyncio.create_task(server.serve(), name=f"embedded-{name}")
                for _ in range(500):
                    if task.done():
                        await task
                    if server.started:
                        break
                    await asyncio.sleep(0.01)
                else:
                    server.should_exit = True
                    raise RuntimeError(f"原生模块 {name} 未能在启动期限内就绪")
                self.runtimes[name] = _Runtime(name, server, task, app)
            except Exception:
                _LOGGER.exception("原生模块 %s 启动失败", name)

    def _build(self, name: str, item: dict[str, Any]) -> Any:
        data_dir = Path(item["data_dir"]).expanduser().resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        if name == "quality":
            from ghrah.subject.quality.app import create_app
            from ghrah.subject.quality.config import QualityHttpConfig

            kwargs = {
                "root": data_dir,
                "model_endpoint": item.get("model_endpoint"),
                "agentconf_db_path": item.get("agentconf_db_path"),
            }
            config = QualityHttpConfig(**{key: value for key, value in kwargs.items() if value})
            return create_app(
                config=config,
                ability_roots=tuple(
                    Path(Path(value).expanduser().resolve())
                    for value in item.get("ability_roots", ())
                ),
            )
        if name != "evolution":
            raise ValueError(f"未知原生模块：{name}")
        from ghrah_evolution.app import create_app

        env = {"GHRAH_EVOLUTION_ROOT": str(data_dir)}
        env.update(
            {
                "GHRAH_EVOLUTION_MODEL_ENDPOINT": item.get("model_endpoint"),
                "GHRAH_EVOLUTION_MODE": item.get("mode"),
                "GHRAH_EVOLUTION_PROJECTS_ROOT": item.get("projects_root"),
                "GHRAH_EVOLUTION_INSTALL_ROOT": item.get("install_root"),
                "GHRAH_EVOLUTION_SUBJECT_DB": item.get("subject_db"),
                "GHRAH_EVOLUTION_GATEWAY_DB": item.get("gateway_db"),
                "GHRAH_EVOLUTION_MODEL_CHAT_COMPLETIONS_URL": item.get("chat_completions_url"),
                "GHRAH_EVOLUTION_MODEL_NAME": item.get("model_name"),
                "GHRAH_EVOLUTION_MODEL_API_KEY_ENV": item.get("model_api_key_env"),
                "GHRAH_EVOLUTION_AGENTCONF_DB": item.get("agentconf_db_path"),
            }
        )
        saved = {key: os.environ.get(key) for key in env}
        try:
            for key, value in env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = str(value)
            return create_app(caller=self.caller)
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def bind_public_url(self, url: str) -> None:
        """下发 Observer 源站，供内嵌模块回调宿主 HTTP 入口。"""
        self.public_url = url
        for runtime in self.runtimes.values():
            runtime.app.state.interface_origin = url

    def handles(self, path: str) -> bool:
        """判断路径是否属于内嵌模块。"""
        return any(
            path == prefix or path.startswith(prefix + "/")
            for name, prefix in _MOUNTS.items()
            if name in self.runtimes
        )

    async def proxy(self, request: web.Request) -> web.Response:
        """透传原生模块请求，并把错误体归一化为宿主可读消息。"""
        name = next(
            (
                key
                for key, prefix in _MOUNTS.items()
                if key in self.runtimes
                and (request.path == prefix or request.path.startswith(prefix + "/"))
            ),
            None,
        )
        if name is None or self.public_url is None:
            return _json_response(
                {"error": "MODULE_UNAVAILABLE", "message": "模块尚未就绪"}, status=503
            )
        runtime = self.runtimes[name]
        port = runtime.server.servers[0].sockets[0].getsockname()[1]
        url = f"http://127.0.0.1:{port}{request.path_qs}"
        body = await request.read() if request.method not in {"GET", "HEAD"} else None
        headers = {"Accept": "application/json"}
        if body:
            headers["Content-Type"] = request.headers.get("Content-Type", "application/json")
        try:
            async with ClientSession(timeout=ClientTimeout(total=120)) as session:
                async with session.request(
                    request.method, url, data=body, headers=headers
                ) as upstream:
                    raw = await upstream.read()
                    status = upstream.status
        except (ClientError, OSError) as exc:
            _LOGGER.warning("原生模块 %s 请求失败：%s", name, exc)
            return _json_response(
                {"error": "MODULE_UNAVAILABLE", "message": f"模块暂不可用：{exc}"}, status=502
            )
        payload: Any
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except UnicodeDecodeError, ValueError:
            payload = None
        if status >= 400:
            detail = payload.get("detail") if isinstance(payload, dict) else payload
            message = _message(detail, status)
            code = detail.get("error") if isinstance(detail, dict) else None
            error: dict[str, Any] = {"error": code or "MODULE_ERROR", "message": message}
            if detail is not None:
                error["detail"] = detail
            return _json_response(error, status=status)
        if isinstance(payload, dict) and "detail" in payload:
            return _json_response(payload["detail"], status=status)
        return _json_response(payload, status=status)

    async def close(self) -> None:
        """通知原生模块退出并等待其生命周期收尾。"""
        for runtime in self.runtimes.values():
            runtime.server.should_exit = True
        for runtime in self.runtimes.values():
            try:
                await asyncio.wait_for(runtime.task, timeout=10)
            except TimeoutError, asyncio.CancelledError:
                runtime.task.cancel()
            except Exception:
                _LOGGER.exception("原生模块 %s 关闭失败", runtime.name)
        self.runtimes.clear()


def _message(detail: Any, status: int) -> str:
    if isinstance(detail, str) and detail.strip():
        return detail
    if isinstance(detail, dict):
        for key in ("message", "error", "code"):
            if isinstance(detail.get(key), str) and detail[key].strip():
                return detail[key]
    if isinstance(detail, list):
        parts = [
            str(item.get("msg") or item.get("message") or item)
            if isinstance(item, dict)
            else str(item)
            for item in detail
        ]
        if parts:
            return "；".join(parts)
    return f"模块请求失败（HTTP {status}）"


async def catalog(request: web.Request) -> web.Response:
    """把旧工作台式目录路径适配到 v0.3 内核的权威只读动作。"""
    embedded: EmbeddedModules = request.app["embedded_modules"]
    if embedded.public_url is None:
        return _json_response(
            {"error": "MODULE_UNAVAILABLE", "message": "宿主尚未就绪"}, status=503
        )
    if request.path == "/api/v1/agentconf/endpoints":
        action, key = "agentconf/endpoint-list", "endpoints"
    elif request.path == "/api/v1/ability-package-groups":
        action, key = "core/ability/catalog-groups", "groups"
    else:
        raise web.HTTPNotFound()
    try:
        async with ClientSession(timeout=ClientTimeout(total=15)) as session:
            async with session.post(
                f"{embedded.public_url}/api/{action}",
                json={},
                headers={"Accept": "application/json"},
            ) as response:
                data = await response.json(content_type=None)
            if response.status >= 400:
                return _json_response(
                    {"error": "CATALOG_UNAVAILABLE", "message": _message(data, response.status)},
                    status=502,
                )
    except (ClientError, OSError, ValueError) as exc:
        return _json_response(
            {"error": "CATALOG_UNAVAILABLE", "message": f"目录暂不可用：{exc}"}, status=502
        )
    if key == "endpoints":
        items = data.get("items", []) if isinstance(data, dict) else []
        items = [
            item for item in items if isinstance(item, dict) and item.get("model_type") == "llm"
        ]
        return _json_response({"endpoints": items})
    return _json_response(data)


def contribution_specs(config: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """由内嵌模块描述生成宿主通用扩展贡献。"""
    specs = []
    for name in sorted(config):
        item = config[name]
        if not item.get("enabled", True):
            continue
        specs.append(
            {
                "point": item.get("point", "instance.dock"),
                "id": item.get("id", name),
                "label": item["label"],
                "order": item.get("order", 100),
                "icon": item.get("icon", f"{name.title()}Icon"),
                "view": item.get("view", f"{name.title()}View"),
            }
        )
    return specs
