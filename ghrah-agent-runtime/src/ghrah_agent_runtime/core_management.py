"""通过受管进程发布 Core Ability Scheme 和管理构件。"""

import asyncio
import sqlite3
from pathlib import Path

from ghrah_core import open_core
from ghrah_core.ability.builtin.core_tools import core_tools
from ghrah_core.ability.package.library import AbilityLibrary
from ghrah_core.errors import CoreError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .ability_api import AbilityApi
from .ability_settings import ability_ports

MOUNT = "/scheme/ability/default"
HTTP_ROOT = "/api/core/ability"
ACTIONS = [
    "catalog_list",
    "catalog_groups",
    "catalog_member",
    "catalog_profile",
    "catalog_reload",
    "agent_list",
    "ability_inspect",
    "ability_grant",
    "ability_revoke",
    "ability_bind",
    "ability_unbind",
]
SCHEMES = [
    {"name": "ability", "contract": "ghrah.abilities/v1", "actions": ACTIONS},
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["publish"]},
]


async def run() -> None:
    """启动 Core 管理宿主，独占打开全部 Core 领域使用的数据库。"""
    async with connect_worker() as worker:
        config = worker.configuration
        service = config["service_id"]
        identities = StaticIdentityConfig.from_dict(config["identities"])
        install_root = config.get("ability_install_root")
        if install_root is not None and (not isinstance(install_root, str) or not install_root):
            raise ValueError("ability_install_root 必须是非空目录路径")
        with open_core(Path(config["data_dir"]) / "core.sqlite3") as core:
            filesystem, mcp = ability_ports(config, worker.caller)
            library = AbilityLibrary(
                core,
                Path(install_root) if install_root else None,
                core_tools,
                filesystem=filesystem,
                mcp=mcp,
            )
            api = AbilityApi(core, library)

            def open_resource(context: ProviderContext, path: str) -> dict:
                if path != "/" or provider.bound[context.scheme_id]["name"] != "ability":
                    raise ProviderFault("NOT_FOUND", "Ability 资源不存在", effect="NO_EFFECT")
                try:
                    grant = identities.grant(context.principal, "system", service)
                except ValueError as exc:
                    raise ProviderFault("ACCESS_DENIED", str(exc), effect="NO_EFFECT") from exc
                actions = sorted(set(ACTIONS) & set(grant["allowed_actions"]))
                if not actions:
                    raise ProviderFault(
                        "ACCESS_DENIED", "缺少 Ability 动作许可", effect="NO_EFFECT"
                    )
                return {
                    "result": "opened",
                    "provider_object_id": "ability",
                    "actions": actions,
                    "grant": {**grant, "allowed_actions": actions},
                }

            async def invoke(
                context: ProviderContext, action: str, arguments: dict
            ) -> ProviderResult:
                if action == "publish":
                    if context.principal != config["administrator"]:
                        raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
                    if not config.get("publish_web", False):
                        return ProviderResult({"published": False}, "NO_EFFECT")
                    handle = await worker.caller.open("/observer", actions=["register"])
                    try:
                        await worker.caller.call(
                            handle,
                            "register",
                            {
                                "component": service,
                                "target": MOUNT,
                                "node": "core.ability-management",
                                "module": "ability.js",
                                "routes": [
                                    {
                                        "method": "POST",
                                        "path": f"{HTTP_ROOT}/{name.replace('_', '-')}",
                                        "action": name,
                                    }
                                    for name in ACTIONS
                                    if name != "catalog_list"
                                ],
                            },
                        )
                    finally:
                        await worker.caller.close(handle)
                    return ProviderResult({"published": True}, "EFFECT_OCCURRED")
                try:
                    return api.invoke(action, arguments)
                except CoreError as exc:
                    raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
                except sqlite3.Error as exc:
                    raise ProviderFault("STORAGE_UNAVAILABLE", "能力数据暂不可用") from exc

            provider = Provider(
                worker.endpoint,
                worker.enrollment,
                SCHEMES,
                open_handler=open_resource,
                invoke_handler=invoke,
            )
            try:
                await provider.serve()
            finally:
                library.close()


if __name__ == "__main__":
    asyncio.run(run())
