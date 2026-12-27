# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""内核到受管服务的连接。只有内核生成的取消通知使用独立名额。"""

import asyncio

from ..client import RpcClient
from ..endpoint import Endpoint


class ProviderPeer(RpcClient):
    def __init__(self, endpoint: Endpoint):
        super().__init__(endpoint)
        self._cancel_slot = asyncio.Lock()

    async def cancel_invocation(
        self, scheme_id: str, invocation_id: str, worker: asyncio.Future
    ) -> None:
        """等待取消回执期间独占控制名额，原执行已结束时撤掉排队的通知。"""
        if worker.done():
            return
        task = asyncio.current_task()
        queued = True

        def stop_waiting(_):
            if queued:
                task.cancel()

        # 排队寿命绑定原执行。进入收发后不能因原回复到达而打断正在写的帧。
        worker.add_done_callback(stop_waiting)
        try:
            async with self._cancel_slot:
                queued = False
                if not worker.done():
                    await self._exchange(
                        {"op": "cancel", "scheme_id": scheme_id, "invocation_id": invocation_id},
                        timeout=0.2,
                    )
        finally:
            queued = False
            worker.remove_done_callback(stop_waiting)
