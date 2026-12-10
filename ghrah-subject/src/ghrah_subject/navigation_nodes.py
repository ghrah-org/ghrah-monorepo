"""发布 Subject 的导航栏、实例设置与 AgentManager 构件。"""

import asyncio

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

SCHEMES = [
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["publish"]},
]
NODES = {
    "navigation": ("subject.navigation", "navigation.js", ["instance"]),
    "instance": ("subject.instance-management", "instance.js", ["settings"]),
    "settings": ("subject.settings", "settings.js", ["agent-templates", "ability", "connections"]),
    "templates": ("subject.agent-templates", "template-page.js", []),
    "agent-manager": ("subject.agent-manager", "agent-manager.js", []),
}


async def run() -> None:
    """在指定层级发布只负责界面组合的节点。"""
    async with connect_worker() as worker:
        config = worker.configuration
        publish_action = "publish_ui" if "observer_publication" in config else "publish"
        node, module, slots = NODES[config["provider"]]

        def open_resource(_context: ProviderContext, _path: str) -> dict:
            raise ProviderFault("NOT_FOUND", "导航节点没有公开调用资源", effect="NO_EFFECT")

        async def invoke(context: ProviderContext, action: str, _arguments: dict) -> ProviderResult:
            if action != publish_action or context.principal != config["administrator"]:
                raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
            if action == "publish_ui":
                from ghrah_observer_backend.publication import publish_ui

                return await publish_ui(worker.caller, config, _arguments)
            handle = await worker.caller.open("/observer", actions=["register"])
            try:
                await worker.caller.call(
                    handle,
                    "register",
                    {
                        "component": config["service_id"],
                        "node": node,
                        "module": module,
                        "routes": [],
                        "slots": slots,
                    },
                )
            finally:
                await worker.caller.close(handle)
            return ProviderResult({"published": True}, "EFFECT_OCCURRED")

        await Provider(
            worker.endpoint,
            worker.enrollment,
            [
                {
                    **spec,
                    "actions": [
                        publish_action if action == "publish" else action
                        for action in spec["actions"]
                    ],
                }
                for spec in SCHEMES
            ],
            open_handler=open_resource,
            invoke_handler=invoke,
        ).serve()


if __name__ == "__main__":
    asyncio.run(run())
