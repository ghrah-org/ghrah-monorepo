"""经管理 HTTP 验证完整分支配置在领取、编辑、撤权和重启后的隔离。"""

import asyncio
import sys

import pytest
from ghrah_kernel.kernel.rpc_payload import result_budget
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.rpc_payload import MAX_SEQUENCE
from ghrah_kernel.wire import MAX_MESSAGE_BYTES
from test_project_input_limits import (
    _AGENT,
    _READ_REF,
    _SEND,
    _edition,
    _project,
    _reply,
    _wait_delivery,
    _wait_state,
)

_READ = _AGENT + "branch-configuration"
_WRITE = _AGENT + "branch-configure"


def _core_size(state):
    return len(
        encode_payload(
            {
                k: v
                for k, v in state.items()
                if k not in {"endpoint_profile", "tool_selection_editable"}
            }
        )
    )


@pytest.mark.skipif(sys.platform != "linux", reason="共享结果依赖 Linux memfd")
@pytest.mark.parametrize("count", [120, 100, 200])
async def test_complete_configuration_after_model_claim(tmp_path, monkeypatch, count):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", "0")
    monkeypatch.setenv("GHRAH_MAPPING_WINDOW_BYTES", "16384")
    names = [f"alias{i:03}" for i in range(1, count + 1)]
    calls = []
    started = asyncio.Event()
    resume = asyncio.Event()

    async def model(request):
        calls.append([tool["function"]["name"] for tool in (await request.json())["tools"]])
        if count == 200:
            started.set()
            await asyncio.wait_for(resume.wait(), 10)
        return _reply(text="收到")

    async with _project(tmp_path, model) as (call, agent, rooms, database):
        a, b = [
            {**agent, "room_id": room.room_id, "branch_id": branch.branch_id}
            for room, branch in rooms
        ]
        grant = {**agent, "ref": _READ_REF}
        await call(_AGENT + "ability-grant", grant)
        await call(_AGENT + "ability-unbind", {**agent, "name": _READ_REF["member"]})
        for name in names:
            await call(_AGENT + "ability-bind", {**grant, "name": name})
        initial = await call(_READ, a)
        assert initial["last_claim"] is None
        assert [row["name"] for row in initial["tools"]] == names
        receipt = await call(_SEND, {**a, "client_request_id": "claim", "text": "执行一次"})
        turn = await _wait_delivery(database, receipt["deliveries"][0]["delivery_id"])
        if count == 200:
            try:
                await asyncio.wait_for(started.wait(), 5)
                active = await call(_READ, a)
                candidate = {**active["configuration"], "system_prompt": "下一轮使用"}
                change = {
                    **a,
                    "expected_head": active["head_node_id"],
                    "configuration": candidate,
                    "expected_revision": active["source_node_id"],
                }
                await call(_WRITE, {**change, "request_id": "queue"})
                pending = await call(_READ, a)
                assert pending["configuration"] == active["configuration"]
                assert pending["pending_configuration"] == candidate
                assert pending["pending_tools"] == active["tools"]
                assert pending["last_claim"] == active["last_claim"]
                await call(
                    _WRITE,
                    {**change, "request_id": "old"},
                    expected_error="BRANCH_CONFIGURATION_CONFLICT",
                )
            finally:
                resume.set()
        await _wait_state(database, turn, "completed")
        assert calls == [names]
        state = await call(_READ, a)
        assert state == await call(_READ, a)
        if count != 200:
            assert state["configuration"] == initial["configuration"]
        assert state["tools"] == initial["tools"]
        assert state["endpoint_profile"] == initial["endpoint_profile"]
        claim = state["last_claim"]
        assert claim["turn_id"] == turn
        assert [row["name"] for row in claim["declarations"]] == names
        assert all(row["ref"] == _READ_REF for row in claim["declarations"] + state["tools"])
        other = await call(_READ, b)
        assert other["last_claim"] is None and other["tools"] == initial["tools"]
        if count >= 120:
            assert _core_size(state) > MAX_MESSAGE_BYTES
        if count == 100:
            # 按真实序列化长度填充，让端点档案只改变第二段的传输选择。
            budget = result_budget(f"invocation:{MAX_SEQUENCE}", MAX_MESSAGE_BYTES)
            config = {**state["configuration"], "system_prompt": ""}
            extra = budget - _core_size({**state, "configuration": config}) - 32
            config["system_prompt"] = "p" * extra
            await call(
                _WRITE,
                {
                    **a,
                    "expected_head": state["head_node_id"],
                    "configuration": config,
                    "request_id": "edge",
                },
            )
            edge = await call(_READ, a)
            assert (
                _core_size(edge)
                <= budget
                < result_budget("invocation:1", MAX_MESSAGE_BYTES)
                < len(encode_payload(edge))
            )
            assert edge["configuration"] == config and edge["last_claim"] == claim
        if count != 120:
            return
        edited = {**state["configuration"], "system_prompt": "保存后的新提示"}
        change = {**a, "expected_head": state["head_node_id"], "configuration": edited}
        await call(_WRITE, {**change, "request_id": "save"})
        await call(_WRITE, {**change, "request_id": "stale"}, expected_error="BRANCH_HEAD_CONFLICT")
        saved = await call(_READ, a)
        assert saved["configuration"] == edited and saved["last_claim"] == claim
        assert saved["tools"] == state["tools"]
    manifest = tmp_path / "edition.toml"
    for key, limit, error in (
        ("GHRAH_SHARED_MAPPING", "0", "MESSAGE_TOO_LARGE"),
        ("GHRAH_RPC_RESULT_BYTES", "65536", "MAPPING_QUOTA_EXCEEDED"),
    ):
        with monkeypatch.context() as env:
            env.setenv(key, limit)
            async with _edition(manifest, {}) as call:
                failure = await call(_READ, a, expected_error=error)
                assert failure["effect"] == "PROVIDER_REPORTED_NO_EFFECT"
                assert await call(_READ, b) == other
    async with _edition(manifest, {}) as call:
        assert await call(_READ, a) == saved
        await call(_AGENT + "ability-revoke", grant)
        revoked = await call(_READ, a)
        assert revoked["last_claim"] == claim
        assert not any(row["declared"] for row in revoked["tools"])
        assert (await call(_READ, b))["last_claim"] is None
    async with _edition(tmp_path / "edition.toml", {}) as call:
        assert await call(_READ, a) == revoked
        assert (await call(_READ, b))["last_claim"] is None
