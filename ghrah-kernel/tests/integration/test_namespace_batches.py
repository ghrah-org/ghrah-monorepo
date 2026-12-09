# SPDX-License-Identifier: Apache-2.0
"""在真实 Kernel 及命名 Provider 上验证整批条件发布。"""

import pytest
from _runtime_host import open_runtime

from ghrah_kernel.client import RemoteError


async def test_namespace_batches_are_atomic_idempotent_and_domain_scoped():
    paths = ("/batch/messages", "/batch/agents", "/batch/abilities")
    async with open_runtime() as host:
        control, caller = host.control, host.observer
        names = host.registrations["names"]["scheme_handles"]["ns"]
        targets = [
            {**host.registrations[service]["scheme_refs"]["probe"], "namespace_id": namespace}
            for service, namespace in (("one", "n1"), ("two", "n2"))
        ]

        def batch(target, revision, **guard):
            return [dict(path=path, revision=revision, target=target, **guard) for path in paths]

        async def replace(identifier, changes):
            return await control.call(
                names,
                "replace_bindings",
                {
                    "scope": "s1",
                    "operation_id": identifier,
                    "changes": changes,
                },
            )

        async def label(path):
            handle = await caller.open(path)
            try:
                return (await caller.call(handle, "context", {}))["label"]
            finally:
                await caller.close(handle)

        assert (await replace("reserve", batch(None, None)))["revisions"] == dict.fromkeys(paths, 1)
        for path in paths:
            with pytest.raises(RemoteError) as blocked:
                await caller.open(path)
            assert blocked.value.code == "PROVIDER_UNAVAILABLE"

        initial = batch(targets[0], 1)
        receipt = await replace("first", initial)
        assert receipt["revisions"] == dict.fromkeys(paths, 2)
        assert (await replace("first", initial)) == receipt
        assert (
            await control.call(
                names,
                "binding_result",
                {
                    "scope": "s1",
                    "operation_id": "first",
                },
            )
        )["result"] == receipt
        with pytest.raises(RemoteError, match="不同请求"):
            await replace("first", batch(None, 2))

        old_handle = await caller.open(paths[0])
        for index, invalid in enumerate(
            (
                {"revision": 1},
                {"target": {}},
                {"path": paths[0] + "/"},
            )
        ):
            changes = batch(targets[1], 2)
            changes[1].update(invalid)
            rejected = await replace(f"rejected-{index}", changes)
            assert "error" in rejected
            assert [await label(path) for path in paths] == ["one"] * 3

        assert (await replace("switch", batch(targets[1], 2)))["revisions"] == dict.fromkeys(
            paths, 3
        )
        assert (await caller.call(old_handle, "context", {}))["label"] == "one"
        await caller.close(old_handle)
        obsolete = batch(None, 2, domain_id=targets[0]["domain_id"])
        assert (await replace("obsolete-withdrawal", obsolete))["error"] == "BINDING_CONFLICT"
        assert [await label(path) for path in paths] == ["two"] * 3
