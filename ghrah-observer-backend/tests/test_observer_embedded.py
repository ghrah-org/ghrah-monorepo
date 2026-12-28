# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""验证内嵌模块代理输出可读的 UTF-8 JSON 消息。"""

from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from ghrah_observer_backend.embedded import EmbeddedModules


def _host(port: int) -> web.Application:
    embedded = EmbeddedModules({})
    embedded.public_url = "http://127.0.0.1:4112"
    socket = SimpleNamespace(getsockname=lambda: ("127.0.0.1", port))
    server = SimpleNamespace(servers=[SimpleNamespace(sockets=[socket])])
    embedded.runtimes["evolution"] = SimpleNamespace(server=server)
    app = web.Application()
    app.router.add_route("*", "/api/v1/evolution/{tail:.*}", embedded.proxy)
    app.router.add_route("*", "/api/v1/quality/{tail:.*}", embedded.proxy)
    return app


async def _config(request: web.Request) -> web.Response:
    return web.json_response({"detail": {"title": "中文标题"}})


async def _missing(request: web.Request) -> web.Response:
    return web.json_response({"detail": "任务不存在: evo-1"}, status=404)


async def _broken(request: web.Request) -> web.Response:
    return web.Response(text="Internal Server Error", status=500, content_type="text/plain")


async def test_proxy_returns_readable_utf8_json_messages():
    upstream = web.Application()
    upstream.router.add_get("/api/v1/evolution/config", _config)
    upstream.router.add_get("/api/v1/evolution/tasks/missing/view", _missing)
    upstream.router.add_get("/api/v1/evolution/tasks/broken/view", _broken)
    async with TestServer(upstream) as server:
        async with TestClient(TestServer(_host(server.port))) as client:
            response = await client.get("/api/v1/evolution/tasks/missing/view")
            text = (await response.read()).decode("utf-8")
            assert response.status == 404
            assert response.headers["Content-Type"] == "application/json; charset=utf-8"
            assert '"message": "任务不存在: evo-1"' in text
            assert "\\u4efb" not in text
            assert await response.json() == {
                "error": "MODULE_ERROR",
                "message": "任务不存在: evo-1",
                "detail": "任务不存在: evo-1",
            }

            response = await client.get("/api/v1/evolution/tasks/broken/view")
            text = (await response.read()).decode("utf-8")
            assert response.status == 500
            assert '"message": "模块请求失败（HTTP 500）"' in text
            assert "\\u6a21" not in text
            assert await response.json() == {
                "error": "MODULE_ERROR",
                "message": "模块请求失败（HTTP 500）",
            }

            response = await client.get("/api/v1/evolution/config")
            text = (await response.read()).decode("utf-8")
            assert response.status == 200
            assert '"title": "中文标题"' in text
            assert "\\u4e2d" not in text
            assert await response.json() == {"title": "中文标题"}

            response = await client.get("/api/v1/quality/status")
            text = (await response.read()).decode("utf-8")
            assert response.status == 503
            assert '"message": "模块尚未就绪"' in text
            assert "\\u6a21" not in text
            assert await response.json() == {
                "error": "MODULE_UNAVAILABLE",
                "message": "模块尚未就绪",
            }
