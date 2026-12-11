# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import os
import time
from pathlib import Path

from _mechanism.contracts import SERVICE_SCHEMES
from ghrah_kernel.mapping import MappingWindow
from ghrah_kernel.provider import Provider, ProviderResult

WINDOW_BYTES = 256 * 1024
STREAM_SIZE = 32 * WINDOW_BYTES + 13
BULK_SIZE = (1 << 30) + 13


def mapping_provider(endpoint, enrollment, caller):
    publishing = 0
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
        if path := arguments.get("hold_mapping"):
            handle = await caller.open(path)
            async with caller.map_readonly(handle, "map", {}, capacity=WINDOW_BYTES):
                await asyncio.Event().wait()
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
                await asyncio.Event().wait()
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
    )
