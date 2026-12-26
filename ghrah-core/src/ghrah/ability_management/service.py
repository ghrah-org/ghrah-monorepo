"""Core Ability 的受管资源及 Web 发布。"""

import sqlite3
from contextlib import ExitStack
from functools import cached_property
from pathlib import Path

from ghrah.ability_management.ability_api import ACTIONS as API_ACTIONS
from ghrah.ability_management.ability_api import AbilityApi
from ghrah.ability_management.ability_settings import (
    execution_pins,
    mcp_tools,
)
from ghrah.ability_management.publication import resolve_publisher
from ghrah.adapters.ability import (
    AbilityAccessAdapter,
    AbilityCatalogAdapter,
    AbilityImportStaging,
    AbilityMembersAdapter,
    AbilityPackageInstaller,
)
from ghrah.builtin_abilities import core_tools
from ghrah.entity.ability_import import (
    IMPORT_ACTIONS,
    IMPORT_MAX_BYTES,
)
from ghrah.legacy.ability.package.library import (
    AbilityLibrary,
    BuiltinHandlers,
)
from ghrah.legacy.core import Core
from ghrah.service.ability import (
    AbilityAccessService,
    AbilityImportService,
    CatalogService,
    InstanceMembersService,
)
from ghrah.service.executor import (
    ACTION,
    DECLARE,
    EXECUTOR_CONTROL,
)
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult

MOUNT = "/scheme/ability/default"
HTTP_ROOT = "/api/core/ability"
ACTIONS = (*API_ACTIONS, *IMPORT_ACTIONS)
SCHEME = {
    "name": "ability",
    "contract": "ghrah.abilities/v1",
    "actions": [*ACTIONS, DECLARE, ACTION, *EXECUTOR_CONTROL],
}


class AbilityManagement:
    """复用同一 Core 实例的权威目录和安装根。"""

    def __init__(self, core: Core, config: dict, handlers: BuiltinHandlers = core_tools) -> None:
        self._publisher = resolve_publisher(config)
        install_root = config.get("ability_install_root")
        if install_root is not None and (not isinstance(install_root, str) or not install_root):
            raise ValueError("ability_install_root 必须是非空目录路径")
        self._root = Path(install_root) if install_root else None
        self._config = config
        mcp = mcp_tools(config)
        python, scripts = execution_pins(config)
        self.library = AbilityLibrary(
            core, self._root, handlers, mcp=mcp, python_readonly=python, scripts=scripts
        )
        self._core = core
        with ExitStack() as cleanup:
            cleanup.callback(self.library.close)
            self.catalog = CatalogService(
                AbilityCatalogAdapter(core.abilities.catalog, self.library)
            )
            self.members = InstanceMembersService(
                AbilityMembersAdapter(core.abilities, self.library)
            )
            self.access = AbilityAccessService(AbilityAccessAdapter(core, self.library))
            self.importer = AbilityImportService(
                AbilityImportStaging(Path(config["data_dir"])),
                AbilityPackageInstaller(core, self.library, mcp),
                self._root,
            )
            cleanup.pop_all()

    @cached_property
    def api(self) -> AbilityApi:
        """仅为旧接口构造兼容动作表，复用当前宿主的服务。"""
        return AbilityApi(self._core, self.library, self.catalog, self.members, self.access)

    def close(self) -> None:
        """关闭上传和安装能力的运行期资源。"""
        try:
            self.importer.close()
        finally:
            self.library.close()

    async def invoke(self, context: ProviderContext, action: str, args: dict) -> ProviderResult:
        """在当前 Core 的目录、配置和安装端口分发。"""
        if action in IMPORT_ACTIONS:
            owner = context.caller_domain_id or context.session_id
            return await self.import_action(owner, action, args)
        return self.api.invoke(action, args)

    async def import_action(self, owner: str | None, action: str, args: dict) -> ProviderResult:
        """以调用所属域执行能力导入动作，并转换存储错误。"""
        try:
            return await self.importer.invoke(owner, action, args)
        except sqlite3.Error as exc:
            raise ProviderFault("STORAGE_UNAVAILABLE", "能力数据暂不可用") from exc

    async def publish(self, caller: KernelClient, args: dict) -> ProviderResult:
        """由 Core 向 Observer 登记自己的构件和管理 HTTP 路由。"""
        config = self._config
        if "observer_publication" in config:
            if self._publisher is None:
                raise ProviderFault(
                    "ACCESS_DENIED", "发行版未选择 Observer 发布", effect="NO_EFFECT"
                )
            return await self._publisher(caller, config, args)
        if not config.get("publish_web", False):
            return ProviderResult({"published": False}, "NO_EFFECT")
        routes = [
            {"method": "POST", "path": f"{HTTP_ROOT}/{name.replace('_', '-')}", "action": name}
            for name in (*API_ACTIONS, "catalog_import_status")
            if name != "ability_members_update"
            and (name != "catalog_list" or config.get("publish_catalog_list") is True)
        ]
        if self._root is not None:
            routes.append(
                {
                    "method": "POST",
                    "path": f"{HTTP_ROOT}/catalog-import",
                    "action": "import_begin",
                    "upload": {
                        "append": "import_append",
                        "finish": "import_finish",
                        "abort": "import_abort",
                        "max_bytes": IMPORT_MAX_BYTES,
                    },
                }
            )
        handle = await caller.open("/observer", actions=["register"])
        try:
            await caller.call(
                handle,
                "register",
                {
                    "component": config["service_id"],
                    "target": MOUNT,
                    "node": "core.ability-management",
                    "module": "ability.js",
                    "routes": routes,
                },
            )
        finally:
            await caller.close(handle)
        return ProviderResult({"published": True}, "EFFECT_OCCURRED")
