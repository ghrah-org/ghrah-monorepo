# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
from types import SimpleNamespace

from ghrah_service_manager.activation import Instance, _agent_host, activate


class _Client:
    async def register(self, domain_id, schemes, mode):
        del mode
        return {
            "domain_id": domain_id,
            "scheme_handles": {item["name"]: f"handle:{item['name']}" for item in schemes},
            "scheme_refs": {},
        }


def test_non_agent_service_dependency_only_admits_executor():
    events = []

    async def hook(key, action, arguments, instance=None):
        del instance
        events.append((key, action, arguments))
        return {}

    core = SimpleNamespace(
        schemes=[
            {
                "name": "agent",
                "contract": "ghrah.core.agent/v1",
                "actions": ["admit", "withdraw", "admit_executor", "withdraw_executor"],
            }
        ],
        dependencies=(),
        bindings=(),
        observer_target=None,
    )
    quality = SimpleNamespace(
        schemes=[{"name": "quality", "contract": "ghrah.quality/v1", "actions": []}],
        dependencies=("core-abilities",),
        bindings=(),
        observer_target=None,
    )
    manager = SimpleNamespace(
        client=_Client(),
        services={"core-abilities": core, "quality": quality},
        namespace="names",
        _hook=hook,
        _check_start_intent=lambda key: None,
    )
    assert _agent_host(core)
    asyncio.run(
        activate(
            manager, "quality", quality, Instance(status={"domain_id": "quality-domain"}), None
        )
    )
    assert [(key, action) for key, action, _ in events] == [
        ("quality", "ready"),
        ("core-abilities", "admit_executor"),
        ("quality", "publish"),
    ]
    executor = events[1][2]
    assert executor == {"service": "quality", "domain_id": "quality-domain", "generation": 0}
