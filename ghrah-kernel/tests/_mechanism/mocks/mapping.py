# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import hashlib
import os
import time
from pathlib import Path

from _mechanism.contracts import SERVICE_SCHEMES
from _mechanism.mocks.mapping_wire import MappingWire
from ghrah_kernel.client import RemoteError
from ghrah_kernel.mapping import MappingWindow, map_descriptor, receive_descriptor
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.provider import Provider, ProviderResult

WINDOW_BYTES = 256 * 1024
STREAM_SIZE = 32 * WINDOW_BYTES + 13
BULK_SIZE = (1 << 30) + 13


def mapping_provider(endpoint, enrollment, caller):
    publishing = 0
    release_writer = asyncio.Event()
    wire = MappingWire(caller)
    actions = SERVICE_SCHEMES["mapping"][0]["actions"]

    def open_resource(context, path):
        return {
            "result": "opened",
            "provider_object_id": path or "/initial",
            "actions": actions,
            "grant": {
                "principal": context.principal,
                "grant_id": "fixture",
                "revision": 2 if path == "/renewed" else 1,
                "allowed_actions": actions,
                "expiry": time.monotonic() + 60,
                "transfer_policy": {"kind": "none"},
                "depth_left": 0,
            },
        }

    async def probe(_context, _action, arguments):
        if "wire" in arguments:
            return ProviderResult(await wire.dispatch(arguments["wire"]), "NO_EFFECT")
        if arguments.get("release_writer"):
            release_writer.set()
            return ProviderResult(None, "NO_EFFECT")
        if arguments.get("mapping_capabilities"):
            return ProviderResult(caller.session.get("shared_mapping"), "NO_EFFECT")
        if path := arguments.get("mapping_controls"):
            handle = await caller.open(path, actions=["map"])
            parameters = {"protocol_version": 1}
            try:
                created = await caller._request(
                    "shared_mapping",
                    **parameters,
                    operation="create",
                    handle=handle,
                    action="map",
                    capacity=WINDOW_BYTES,
                    mapping_mode="snapshot",
                    payload=encode_payload({}),
                )
                reference = created.meta["reference"]
                fd = await receive_descriptor(created.meta["data_offer"])
                with map_descriptor(fd, WINDOW_BYTES) as region:
                    assert region[0] == ord("O")
                    status = await caller._request(
                        "shared_mapping", **parameters, operation="query", reference=reference
                    )
                    assert status.meta["host_delivered"] and not status.meta["sdk_confirmed"]
                    with_mixed_fields = {
                        **parameters,
                        "operation": "cancel",
                        "request_id": created.req_id,
                        "reference": reference,
                    }
                    try:
                        await caller._request("shared_mapping", **with_mixed_fields)
                    except RemoteError as exc:
                        assert exc.code == "INVALID_ARGUMENT"
                    else:
                        raise AssertionError("混合控制参数应在分派前拒绝")
                    confirmed = await caller._request(
                        "shared_mapping", **parameters, operation="confirm", reference=reference
                    )
                    assert confirmed.meta["claimed"]
                released = await caller._request(
                    "shared_mapping", **parameters, operation="release", reference=reference
                )
                duplicate = await caller._request(
                    "shared_mapping", **parameters, operation="release", reference=reference
                )
                return ProviderResult(
                    [released.meta["released"], duplicate.meta["released"]], "NO_EFFECT"
                )
            finally:
                await caller.close(handle)
        if path := arguments.get("hold_mapping"):
            handle = await caller.open(path)
            try:
                async with caller.map_readonly(
                    handle,
                    "map",
                    {"hold": arguments.get("hold_publish", False)},
                    capacity=WINDOW_BYTES,
                ):
                    await asyncio.Event().wait()
            finally:
                await caller.close(handle)
        if path := arguments.get("read_mapping"):
            digest = hashlib.sha256()
            handle = await caller.open(path, actions=arguments.get("handle_actions"))
            try:
                if arguments.get("windows"):
                    async with caller.map_windows(
                        handle, "map", {}, capacity=arguments.get("capacity", WINDOW_BYTES)
                    ) as windows:
                        async for view in windows:
                            assert view.data.readonly
                            digest.update(view.data)
                else:
                    async with caller.map_readonly(
                        handle,
                        arguments.get("mapping_action", "map"),
                        arguments.get("mapping_arguments", {}),
                        capacity=arguments["capacity"],
                    ) as view:
                        assert view.data.readonly
                        digest.update(view.data)
                return ProviderResult(
                    {"pid": os.getpid(), "digest": digest.hexdigest()}, "NO_EFFECT"
                )
            except RemoteError as exc:
                return ProviderResult({"error": exc.code}, "NO_EFFECT")
            finally:
                await caller.close(handle)
        if path := arguments.get("revoke_mapping"):
            handle = await caller.open(path)
            try:
                receipt = await caller._request(
                    "map",
                    handle=handle,
                    action="map",
                    capacity=WINDOW_BYTES,
                    mapping_mode="snapshot",
                    payload=encode_payload({}),
                )
                await caller.revoke({"type": "handle", "handle": handle})
                try:
                    await receive_descriptor(receipt.meta["data_offer"])
                except RemoteError as exc:
                    return ProviderResult(exc.code, "NO_EFFECT")
                raise AssertionError("撤权后领取了快照")
            finally:
                await caller.close(handle)
        if "address_space_headroom" in arguments:
            import resource

            headroom = arguments["address_space_headroom"]
            current = int(Path("/proc/self/statm").read_text().split()[0]) * os.sysconf(
                "SC_PAGE_SIZE"
            )
            _, maximum = resource.getrlimit(resource.RLIMIT_AS)
            resource.setrlimit(
                resource.RLIMIT_AS, (maximum if headroom is None else current + headroom, maximum)
            )
        return ProviderResult(publishing, "NO_EFFECT")

    async def publish(context, _action, arguments, offset, target):
        nonlocal publishing
        publishing += 1
        try:
            path = context.provider_object_id
            if path == "/bulk":
                assert context.mapping_transfer
            sizes = {
                "/stream": STREAM_SIZE,
                "/bulk": BULK_SIZE,
                "/resume": (1 << 32) + 17,
                "/empty": 0,
            }
            size = sizes.get(path, offset + len(target))
            mark = (
                bytes([offset // WINDOW_BYTES % 256])
                if path in sizes
                else (b"N" if path == "/renewed" else b"O")
            )
            length = min(len(target), max(0, size - offset))
            if length:
                target[:length] = mark * length
            if arguments.get("hold"):
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    if not arguments.get("retain_after_cancel"):
                        raise
                    await release_writer.wait()
            version = "changed" if arguments.get("drift") and offset else "fixture-1"
            return MappingWindow(length, offset + length >= size, version)
        finally:
            publishing -= 1

    return Provider(
        endpoint,
        enrollment,
        SERVICE_SCHEMES["mapping"],
        open_handler=open_resource,
        invoke_handler=probe,
        map_handler=publish,
        mapping_actions={"mapping": ["map"]},
    )
