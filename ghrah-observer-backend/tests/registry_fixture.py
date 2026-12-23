# SPDX-License-Identifier: Apache-2.0
"""用 SDK 上下文从真实分派入口驱动登记。"""

from unittest.mock import Mock

from ghrah_kernel.context import ProviderContext
from ghrah_observer_backend.bootstrap.provider_host import ProviderHost, publisher_id
from ghrah_observer_backend.registry import Registry as RuntimeRegistry
from ghrah_observer_backend.routing.facades.registry import RegistryFacade

ADMIN = ProviderContext("admin", "session", None, None, "lifecycle", "root")


def publisher(component, domain):
    return ProviderContext(publisher_id(component), "session", domain, None, "observer", "registry")


class Registry(RuntimeRegistry):
    def __init__(self, caller, assets, *args, **kwargs):
        super().__init__(caller, assets, *args, **kwargs)
        self.caller = caller
        self.identities = Mock()
        self.identities.grant.return_value = {"allowed_actions": ["register"]}
        self.host = ProviderHost(
            RegistryFacade(self.registrations, "http://test"),
            self.identities,
            "observer",
            "admin",
            frozenset(assets),
            lambda key: key,
        )

    async def _change(self, action, data):
        return (await self.host.invoke(ADMIN, action, data)).reported_effect == "EFFECT_OCCURRED"

    async def admit(self, component, domain):
        return await self._change("admit", {"service": component, "domain_id": domain})

    async def admit_managed(self, component, domain, generation):
        return await self._change(
            "admit", {"service": component, "domain_id": domain, "generation": generation}
        )

    async def withdraw(self, domain):
        return await self._change("withdraw", {"domain_id": domain})

    async def withdraw_managed(self, component, domain, generation):
        return await self._change(
            "withdraw", {"service": component, "domain_id": domain, "generation": generation}
        )

    async def publish(self, context, data):
        trusted = ProviderContext(
            context.principal, "session", context.caller_domain_id, None, "observer", "registry"
        )
        return (
            await self.host.invoke(trusted, "register", data)
        ).reported_effect == "EFFECT_OCCURRED"


async def published(caller, root, route):
    (root / "test.js").touch()
    caller.open_receipt.return_value = {"domain_id": "d", "handle_id": "original"}
    registry = Registry(caller, {"test": root})
    await registry.admit("test", "d")
    await registry.publish(
        publisher("test", "d"),
        {
            "component": "test",
            "module": "test.js",
            "node": "test",
            "target": "/test",
            "routes": [route],
        },
    )
    return registry
