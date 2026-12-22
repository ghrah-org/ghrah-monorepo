"""核验实际预算计算、折叠边界以及私有文件的访问范围。"""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from ghrah.bootstrap.executor import build_executor_service
from ghrah.entity import ExecutionRequest, ManagedAddress, ToolReference
from ghrah.legacy.ability.records import encode_payload_json, encode_tool_json
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.model_options import ModelOptions
from ghrah.legacy.agents.entity.turn_contracts import ModelInputBudget
from ghrah.legacy.agents.service.action_chain import ActionChains
from ghrah.legacy.agents.service.history import AgentHistory
from ghrah.legacy.agents.service.model_tool_wire import read_chat_calls
from ghrah.legacy.agents.service.turn_budget import fold_budget
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.payload_files import PayloadFiles
from ghrah_kernel.rpc_requests import RequestError


def test_fold_budget_uses_effective_watermark_and_reservation():
    model = ModelInputBudget(500, None, 500, 20000, 2000)
    assert fold_budget(model, ModelOptions()) == 1500
    options = ModelOptions(compaction_threshold=70, payload_fold_percent=15)
    assert fold_budget(model, options) == 1800
    for mode in ("overflow", "manual"):
        assert fold_budget(model, options.model_copy(update={"compaction_mode": mode})) == 2700
    assert fold_budget(ModelInputBudget(500, 10000, 500, 20000, 2000), options) == 1050
    assert fold_budget(ModelInputBudget(500, 10000), options) == 1050
    assert fold_budget(ModelInputBudget(500, None), options) is None
    assert fold_budget(ModelInputBudget(0, None, 0, 256, 255), options) == 1
    assert "payload_fold_percent" not in ModelOptions().model_dump()


@pytest.mark.parametrize("value", [0, 101, True, 1.5, "50"])
def test_invalid_fold_percentage(value):
    with pytest.raises(CoreError):
        ModelOptions.validate_wire({"payload_fold_percent": value})


@pytest.mark.parametrize("size", [32767, 32768, 32769])
def test_arguments_are_accepted_before_projection(tmp_path, size):
    arguments = {"text": "a" * (size - 11)}
    raw = encode_payload_json(arguments)
    assert len(raw) == size
    function = {"name": "write", "arguments": raw}
    (call,) = read_chat_calls(
        {"tool_calls": [{"id": "c", "type": "function", "function": function}]}
    )
    assert call.arguments == arguments
    with closing(sqlite3.connect(tmp_path / "core.db")) as db:
        files = PayloadFiles(db, "agent", "branch")
        preview = files.project(arguments, 32768)
        if size <= 32768:
            assert preview == arguments
            assert not list(tmp_path.glob("*.payloads"))
            assert encode_tool_json(arguments) == raw
        else:
            assert preview["bytes"] == size
            assert len(encode_payload_json(preview).encode()) <= 32768
            with pytest.raises(CoreError):
                encode_tool_json(arguments)


def test_history_payload_page_uses_the_call_branch_and_saved_step_budget(tmp_path):
    address = ManagedCallAddress("agent", "run", None, "main", "delivery", "turn", 1, 2, 0, "tool")
    with closing(sqlite3.connect(tmp_path / "core.db")) as db:
        db.execute("CREATE TABLE turn_tool_snapshots(turn_id TEXT, iteration INTEGER, policy TEXT)")
        db.execute(
            "INSERT INTO turn_tool_snapshots VALUES (?, ?, ?)",
            ("turn", 1, json.dumps({"payload_fold_bytes": 120})),
        )
        history = AgentHistory(db, ActionChains(db))
        raw = encode_payload_json({"text": "正文" * 100})
        files = PayloadFiles(db, address.agent_id, address.branch_id)
        name = files.reference(raw.encode())["file_ref"]
        page = history.payload_page(address, file_ref=name, offset=3, limit=150)
        assert len(encode_payload_json(page).encode()) <= 120
        assert 3 < page["next_offset"] < 153
        assert page["text"] == raw[3 : page["next_offset"]]
        with pytest.raises(CoreError) as denied:
            history.payload_page(replace(address, branch_id="other"), file_ref=name)
        assert denied.value.code == "PAYLOAD_UNAVAILABLE"


def test_unicode_projection_survives_restart_and_is_scoped(tmp_path):
    data = {"effect": "success", "text": '答😊"\\\n' * 100}
    raw = encode_payload_json(data)
    path = tmp_path / "core.db"
    with closing(sqlite3.connect(path)) as db:
        files = PayloadFiles(db, "a", "b")
        projected = files.project(data, 240, result=True)
        assert projected["effect"] == "success"
        assert "effect" not in files.project(data, 240)
        assert raw.startswith(projected["head"]) and raw.endswith(projected["tail"])
        assert "�" not in str(projected)
        assert len(encode_payload_json(projected).encode()) <= 240
        name = projected["file_ref"]
        assert files.reference(raw.encode())["file_ref"] == name
        (file,) = tmp_path.rglob("*.json")
        assert json.loads(file.read_bytes()) == data
    with closing(sqlite3.connect(path)) as db:
        for scope in [("a", "other"), ("other", "b")]:
            with pytest.raises(CoreError, match="当前分支"):
                PayloadFiles(db, *scope).page(name, 0, 10)
        files = PayloadFiles(db, "a", "b")
        text = ""
        while True:
            page = files.page(name, len(text), 500, budget=120)
            assert len(encode_payload_json(page).encode()) <= 120
            text += page["text"]
            if page["next_offset"] is None:
                break
            assert page["next_offset"] == len(text)
        assert text == raw
        for offset in (-1, True, len(raw)):
            with pytest.raises(CoreError):
                files.page(name, offset, 1)
        with pytest.raises(CoreError, match="单个字符"):
            files.page(name, 0, 100, budget=1)
        with pytest.raises(CoreError, match="引用无效"):
            files.page("../" + name, 0, 1)
        file.write_bytes(b"{}")
        with pytest.raises(CoreError, match="完整性"):
            files.page(name, 0, 1)
        file.unlink()
        with pytest.raises(CoreError, match="当前分支"):
            files.page(name, 0, 1)
        target = tmp_path / "other"
        target.write_bytes(raw.encode())
        file.symlink_to(target)
        with pytest.raises(CoreError, match="当前分支"):
            files.page(name, 0, 1)


@pytest.mark.parametrize("invocation", [None, "submitted"])
async def test_executor_request_failure_evidence(invocation):
    caller = AsyncMock()
    caller.invoke.side_effect = RequestError("MAPPING_LIMIT", invocation)
    executor = build_executor_service(caller, AsyncMock(), {})
    call = ExecutionRequest(
        ToolReference("demo.tools", "0.1.0", "echo"),
        ManagedAddress("agent", "instance", None, "branch", "delivery", "turn", 1, 1, 0, "binding"),
        {},
        None,
        lambda: None,
    )
    with pytest.raises(CoreError) as caught:
        await executor._invoke("handle", "execute", call, effectful=True)
    if invocation:
        assert caught.value.code == "TOOL_EFFECT_UNKNOWN" and caught.value.effect_unknown
        caller.close.assert_awaited_once_with(invocation)
    else:
        assert caught.value.code == "MAPPING_LIMIT" and not caught.value.effect_unknown
        caller.close.assert_not_awaited()
