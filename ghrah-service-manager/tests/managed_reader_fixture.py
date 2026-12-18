"""通过受管调用端验证 Core 跨帧查询结果。"""

import asyncio

from core_executor_fixture import SCHEMES
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.wire import MAX_MESSAGE_BYTES
from ghrah_kernel.worker import connect_worker


async def _check(caller):
    agents = await caller.open("/scheme/agent/default")
    messages = await caller.open("/scheme/message/default")
    abilities = await caller.open("/scheme/ability/default")
    ref = {"package": "ghrah.core", "version": "0.1.0", "member": "branch_info"}
    create = {"name": "reader", "request_id": "one", "abilities": [{**ref, "kind": "operation"}]}
    created = await caller.call(agents, "agent_create", create)
    agent = {"agent_id": created["agent_id"]}
    state = await caller.call(agents, "agent_get", agent)
    branch = {**agent, "branch_id": state["default_branch_id"]}
    names = [f"alias{i:03}" for i in range(200)]
    for name in names:
        await caller.call(abilities, "ability_bind", {**agent, "ref": ref, "name": name})
    view = await caller.call(agents, "agent_branch_configuration", branch)
    assert len(encode_payload(view)) > MAX_MESSAGE_BYTES
    assert [item["name"] for item in view["tools"]] == [*names, "branch_info"]
    # 文本块在回执中同时提供原始块和完整文本，输入仍能放进普通帧。
    text = "x" * 36000
    payload = {
        "targets": [branch],
        "blocks": [{"type": "text", "text": text}],
        "client_request_id": "large",
    }
    sent = await caller.call(messages, "message_send", payload)
    reply = await caller.call(messages, "message_get", {"message_id": sent["message_id"]})
    assert len(encode_payload(reply)) > MAX_MESSAGE_BYTES
    assert reply["delivery"]["text"] == text
    assert reply["delivery"]["blocks"] == payload["blocks"]


async def run() -> None:
    """查询成功且内容完整后才允许服务就绪。"""
    async with connect_worker(
        accept_shared_mapping=True, rpc_payload_directions=("result",)
    ) as worker:

        def deny(context, path):
            raise ProviderFault("ACCESS_DENIED", "测试服务没有公开路径", effect="NO_EFFECT")

        async def invoke(context, action, args):
            assert action == "publish"
            await _check(worker.caller)
            return ProviderResult({}, "EFFECT_OCCURRED")

        await Provider(
            worker.endpoint, worker.enrollment, SCHEMES, open_handler=deny, invoke_handler=invoke
        ).serve()


if __name__ == "__main__":
    asyncio.run(run())
