# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""从受管进程直接发送 Shared Mapping E1 操作，绕过 SDK 窗口迭代器。"""

import asyncio
import os
import subprocess
import sys

from ghrah_kernel.client import RemoteError
from ghrah_kernel.mapping import map_descriptor, receive_descriptor
from ghrah_kernel.payloads import encode_payload


class MappingWire:
    def __init__(self, caller):
        self.caller = caller
        self.views = {}
        self.calls = {}
        self.children = {}

    async def dispatch(self, parameters):
        command = parameters["command"]
        if command == "open":
            return await self.caller.open(parameters["path"], actions=["map"])
        if command == "disconnect":
            await self.caller.aclose()
            return None
        if command == "close_view":
            self.views.pop(parameters["reference"]).close()
            return None
        if command == "wait":
            return await self.calls.pop(parameters["request_id"])
        meta = {"op": "shared_mapping", "protocol_version": 1, **parameters["meta"]}
        payload = encode_payload(parameters["body"]) if "body" in parameters else None
        if command == "begin":
            started = asyncio.get_running_loop().create_future()
            task = asyncio.create_task(
                self.exchange(meta, payload, lambda request: started.set_result(request.req_id))
            )
            request_id = await started
            self.calls[request_id] = task
            return request_id
        result = await self.exchange(meta, payload)
        if "take" in parameters and "data_offer" in result:
            fd = await receive_descriptor(result.pop("data_offer"))
            if parameters["take"] == "child":
                try:
                    process = subprocess.Popen(
                        [sys.executable, "-c", "import time; time.sleep(10)"], pass_fds=(fd,)
                    )
                    self.children[process.pid] = process
                    result["pid"] = process.pid
                finally:
                    os.close(fd)
            else:
                view = map_descriptor(fd, max(1, result["length"]))
                self.views[result["reference"]] = view
                result["first_byte"] = view[0]
        return result

    async def exchange(self, meta, payload, prepare=None):
        try:
            reply = await self.caller.rpc.exchange(meta, payload, prepare=prepare)
        except RemoteError as exc:
            return {"error": exc.code}
        return {"error": reply.error.code} if reply.error is not None else reply.meta
