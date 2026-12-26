# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""运行 Observer Provider 与同源 HTTP 入口。"""

from pathlib import Path

from aiohttp import web
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import Provider
from ghrah_kernel.worker import connect_worker

from ..desktop.applications import applications
from ..desktop.modules import modules
from ..linux.blender import programs
from ..registry import Registry
from ..routing.facades.registry import RegistryFacade
from ..server import application
from .provider_host import ProviderHost, publisher_id
from .validation import declarations


async def run() -> None:
    """运行 Observer，内核连接结束时关闭 HTTP 和目录流。"""
    async with connect_worker(
        accept_shared_mapping=True, rpc_payload_directions=("request", "result")
    ) as worker:
        config = dict(worker.configuration)
        schemes = (
            declarations(service=Path(config["service_declaration"]))
            if "service_declaration" in config
            else declarations()
        )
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
        service_id = config["service_id"]
        if not isinstance(service_id, str) or not service_id.strip():
            raise ValueError("Observer 服务标识无效")
        # 没有发布方时，管理器不注入资源映射。
        roots = config.get("asset_roots", {})
        if not isinstance(roots, dict):
            raise ValueError("构件资源目录映射无效")
        assets = {key: Path(value).resolve(strict=True) for key, value in roots.items()}
        if any(not isinstance(key, str) or not key.strip() for key in assets):
            raise ValueError("构件标识无效")

        def components(name: str) -> frozenset[str]:
            keys = config.get(name, [])
            if not isinstance(keys, list) or any(
                not isinstance(key, str) or key not in assets for key in keys
            ):
                raise ValueError(f"{name} 必须为已配置的构件名称列表")
            return frozenset(keys)

        static = modules(config, assets)
        tabs = components("desktop_tabs")
        lenders = components("desktop_lenders")
        hosts = components("desktop_borrow_hosts")
        desktop = applications(
            config,
            frozenset(assets),
            tabs=tabs,
            lenders=lenders,
            hosts=hosts,
            files=components("desktop_files"),
        )
        registry = Registry(
            worker.caller,
            assets,
            config.get("placements"),
            config.get("observer_publications"),
            applications=desktop,
            static_modules=static,
            rpc_request_actions=config.get("rpc_request_actions", {}),
        )
        for component in config.get("observer_publications", {}):
            grant = identities.grant(publisher_id(component), "system", service_id)
            if "register" not in grant["allowed_actions"]:
                raise ValueError(f"受管构件没有登记许可 {component}")
        administrator = config["administrator"]
        if not isinstance(administrator, str) or not administrator.strip():
            raise ValueError("Observer 管理主体无效")

        launchers = programs(config.get("desktop_blender"))
        borrow_programs = config.get("desktop_borrow_programs", [])
        if not isinstance(borrow_programs, list) or any(
            not isinstance(key, str) or key not in launchers for key in borrow_programs
        ):
            raise ValueError("desktop_borrow_programs 必须为已配置的原生程序标题列表")
        app = application(
            registry,
            shell,
            theme_css,
            tabbed=tabs,
            lenders=lenders,
            programs=launchers,
            borrow_hosts=hosts,
            borrow_programs=frozenset(borrow_programs),
        )
        runner = web.AppRunner(app, shutdown_timeout=0.25)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", config.get("port", 0)).start()
            host, port = runner.addresses[0]
            url = f"http://{host}:{port}"

            host_adapter = ProviderHost(
                RegistryFacade(registry.registrations, url),
                identities,
                service_id,
                administrator,
                frozenset(assets.keys() - static.keys()),
                lambda key: provider.bound[key]["name"],
            )
            provider = Provider(
                worker.endpoint,
                worker.enrollment,
                schemes,
                open_handler=host_adapter.open_registry,
                invoke_handler=host_adapter.invoke,
            )
            await provider.serve()
        finally:
            registry.registrations.stop()
            try:
                await runner.cleanup()
            finally:
                await registry.targets.close()
