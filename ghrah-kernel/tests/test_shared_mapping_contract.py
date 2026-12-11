# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import hashlib
import json
import sys
from pathlib import Path

import pytest
from _mechanism.bootstrap import open_service_chain
from test_mapping_capacity import _wait_for_stat
from test_shared_mapping import _PATH, WINDOW_BYTES, mount_mapping, pending

from ghrah_kernel.client import RemoteError
from ghrah_kernel.mapping_contract import MAPPING_VERSION, OPERATIONS, SHARED_MAPPING

ASSETS = Path(__file__).resolve().parents[2] / "contracts/kernel/shared-mapping/v1"


def test_python_operations_match_the_common_contract():
    contract = json.loads((ASSETS / "contract.json").read_text())
    assert contract["extension"] == SHARED_MAPPING and contract["version"] == MAPPING_VERSION
    assert OPERATIONS == {
        operation: (set(fields["required"]), set(fields["optional"]))
        for operation, fields in contract["operations"].items()
    }


@pytest.mark.skipif(sys.platform != "linux", reason="首批协商后的实际交接在 Linux 验收")
async def test_opt_in_authentication_and_explicit_snapshot_controls():
    async with open_service_chain(kernel_env={"GHRAH_SHARED_MAPPING": "1"}) as host:
        await mount_mapping(host)
        consumer = await host.start_service("mapping-consumer", "mapping")
        handle = consumer["scheme_handles"]["mapping"]

        async def probe(arguments):
            return await host.control.call(handle, "probe", arguments)

        contract = json.loads((ASSETS / "contract.json").read_text())
        policy = await host.control.mapping_policy_status()
        assert await probe({"mapping_capabilities": True}) == {
            "role": "reader",
            "version": 1,
            "backend": "linux-memfd",
            "admission_generation": policy["admission_generation"],
            "modes": contract["modes"],
            **contract["defaults_linux"],
        }
        assert "mapping_v2" not in host.observer.session
        info = await host.observer.call(host.observer.session["sys_handle"], "info", {})
        assert "mapping_max_bytes" not in info

        requested = {"read_mapping": _PATH, "capacity": WINDOW_BYTES}
        assert (await probe(requested))["digest"] == hashlib.sha256(b"O" * WINDOW_BYTES).hexdigest()
        assert await probe({**requested, "mapping_action": "probe"}) == {"error": "ACCESS_DENIED"}
        assert await probe({**requested, "handle_actions": ["probe"]}) == {"error": "ACCESS_DENIED"}
        assert (await probe({**requested, "windows": True}))["digest"] == hashlib.sha256(
            b"O" * WINDOW_BYTES
        ).hexdigest()
        streamed = hashlib.sha256()
        for index in range(32):
            streamed.update(bytes([index]) * WINDOW_BYTES)
        streamed.update(bytes([32]) * 13)
        stream = await probe({**requested, "read_mapping": _PATH + "/stream", "windows": True})
        assert stream["digest"] == streamed.hexdigest()
        assert await probe(
            {**requested, "read_mapping": "/scheme/ability/main", "mapping_action": "echo"}
        ) == {"error": "NOT_SUPPORTED"}
        assert await probe({**requested, "read_mapping": _PATH + "/stream"}) == {
            "error": "PROTOCOL_ERROR"
        }
        assert await probe({"mapping_controls": _PATH}) == [True, False]
        invocation = await host.control.invoke(
            handle, "probe", {"hold_mapping": _PATH, "hold_publish": True}
        )
        await pending(host, 1)
        await host.control.cancel(invocation)
        await pending(host, 0)
        await host.control.close(invocation)
        await _wait_for_stat(host, "mapping_reserved_bytes", 0)

        unnegotiated = await host.observer.open(_PATH)
        with pytest.raises(RemoteError) as denied:
            await host.observer._request(
                SHARED_MAPPING,
                operation="create",
                protocol_version=1,
                handle=unnegotiated,
                action="map",
                capacity=WINDOW_BYTES,
                mapping_mode="snapshot",
            )
        assert denied.value.code == "NOT_SUPPORTED"
        with pytest.raises(RemoteError) as legacy:
            async with host.observer.map_readonly(unnegotiated, "map", {}, capacity=WINDOW_BYTES):
                pytest.fail("正式配置默认不接纳旧模式")
        assert legacy.value.code == "NOT_SUPPORTED"


@pytest.mark.skipif(sys.platform != "linux", reason="旧模式兼容验证依赖 Linux memfd")
async def test_legacy_snapshot_requires_explicit_opt_in_when_trial_is_enabled():
    environment = {"GHRAH_SHARED_MAPPING": "1", "GHRAH_SHARED_MAPPING_LEGACY": "1"}
    async with open_service_chain(kernel_env=environment) as host:
        await mount_mapping(host)
        assert SHARED_MAPPING not in host.observer.session
        assert "mapping_v2" in host.observer.session
        handle = await host.observer.open(_PATH)
        async with host.observer.map_readonly(handle, "map", {}, capacity=WINDOW_BYTES) as view:
            assert view.data.readonly and view.data[0] == ord("O")
