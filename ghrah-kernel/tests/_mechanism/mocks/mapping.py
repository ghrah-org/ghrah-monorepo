# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import time

from _mechanism.contracts import SERVICE_SCHEMES
from ghrah_kernel.mapping import MappingWindow
from ghrah_kernel.provider import Provider, ProviderResult

WINDOW_BYTES = 256 * 1024
STREAM_SIZE = 32 * WINDOW_BYTES + 13


def mapping_provider(endpoint, enrollment):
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

    def probe(_context, _action, _arguments):
        return ProviderResult(publishing, "NO_EFFECT")

    async def publish(context, _action, arguments, offset, target):
        nonlocal publishing
        publishing += 1
        try:
            path = context.provider_object_id
            size = STREAM_SIZE if path == "/stream" else len(target)
            mark = (
                bytes([offset // WINDOW_BYTES])
                if path == "/stream"
                else (b"N" if path == "/renewed" else b"O")
            )
            length = min(len(target), max(0, size - offset))
            if length:
                target[:length] = mark * length
            if arguments.get("hold"):
                await asyncio.Event().wait()
            return MappingWindow(length, offset + length >= size)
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
