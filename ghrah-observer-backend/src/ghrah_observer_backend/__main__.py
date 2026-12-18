# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""运行 Observer Provider 与同源 HTTP 入口。"""

import asyncio
from pathlib import Path

from aiohttp import web
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .linux.blender import programs
from .registry import Registry
from .server import application

SCHEMES = [
    {"name": "observer", "contract": "ghrah.observer.registry/v1", "actions": ["register"]},
    {
        "name": "lifecycle",
        "contract": "ghrah.service-lifecycle/v1",
        "actions": ["ready", "admit", "withdraw"],
    },
]


async def run() -> None:
    """运行 Observer，内核连接结束时关闭 HTTP 和目录流。"""
    async with connect_worker(
        accept_shared_mapping=True, rpc_payload_directions=("request", "result")
    ) as worker:
        config = worker.configuration
        identities = StaticIdentityConfig.from_dict(config["identities"])
        shell = Path(config["web_root"]).resolve(strict=True)
        for asset in ("index.html", "app.js", "style.css", "vue.js"):
            if not (shell / asset).is_file():
                raise ValueError(f"缺少 Observer 构建产物：{asset}")
        theme_css = None
        if "style_root" in config:
            theme_css = Path(config["style_root"]).resolve() / "theme.css"
            if not theme_css.is_file():
                raise ValueError(f"缺少样式组件构建产物：{theme_css}")
        assets = {
            key: Path(value).resolve(strict=True) for key, value in config["asset_roots"].items()
        }
        if any(not path.is_dir() for path in assets.values()):
            raise ValueError("构件产物目录无效")
        registry = Registry(
            worker.caller,
            assets,
            config.get("placements"),
            config.get("observer_publications"),
            rpc_request_actions=config.get("rpc_request_actions", {}),
        )
        lenders = config.get("desktop_lenders", [])
        if not isinstance(lenders, list) or any(
            not isinstance(key, str) or key not in assets for key in lenders
        ):
            raise ValueError("desktop_lenders 必须为已配置的构件名称列表")
        app = application(
            registry,
            shell,
            theme_css,
            lenders=frozenset(lenders),
            programs=programs(config.get("desktop_blender")),
        )
        runner = web.AppRunner(app, shutdown_timeout=0.25)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", config.get("port", 0)).start()
            host, port = runner.addresses[0]
            url = f"http://{host}:{port}"

            def open_registry(context: ProviderContext, path: str) -> dict:
                if path != "/":
                    raise ProviderFault("NOT_FOUND", "未知 Observer 资源", effect="NO_EFFECT")
                grant = identities.grant(context.principal, "system", config["service_id"])
                return {
                    "result": "opened",
                    "provider_object_id": "registry",
                    "actions": ["register"],
                    "grant": grant,
                }

            async def invoke(context: ProviderContext, action: str, args: dict) -> ProviderResult:
                if action == "register":
                    changed = await registry.publish(context, args)
                    return ProviderResult(
                        {
                            "registered": True,
                            **({"changed": changed} if "generation" in args else {}),
                        },
                        "EFFECT_OCCURRED" if changed else "NO_EFFECT",
                    )
                if context.principal != config["administrator"]:
                    raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
                if action == "ready":
                    return ProviderResult({"observer_url": url}, "NO_EFFECT")
                if action == "admit":
                    if "generation" in args:
                        admitted = await registry.admit_managed(
                            args["service"], args["domain_id"], args["generation"]
                        )
                    else:
                        admitted = registry.admit(args["service"], args["domain_id"])
                    return ProviderResult(
                        {"admitted": admitted}, "EFFECT_OCCURRED" if admitted else "NO_EFFECT"
                    )
                if action == "withdraw":
                    if "generation" in args:
                        withdrawn = await registry.withdraw_managed(
                            args["service"], args["domain_id"], args["generation"]
                        )
                    else:
                        withdrawn = await registry.withdraw(args["domain_id"])
                    return ProviderResult(
                        {"withdrawn": withdrawn}, "EFFECT_OCCURRED" if withdrawn else "NO_EFFECT"
                    )
                raise ProviderFault("NOT_SUPPORTED", "未知 Observer 动作", effect="NO_EFFECT")

            await Provider(
                worker.endpoint,
                worker.enrollment,
                SCHEMES,
                open_handler=open_registry,
                invoke_handler=invoke,
            ).serve()
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(run())
