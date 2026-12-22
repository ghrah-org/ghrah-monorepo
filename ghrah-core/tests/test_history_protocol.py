"""比对声明、真实分派、生成来源和仅由单动作说明构造的调用。"""

import inspect
import json
import runpy
import tomllib
from unittest.mock import patch

import pytest
import yaml
from ghrah.agent_management import (
    HISTORY,
    HISTORY_FRAGMENT_SIZE,
    HISTORY_HANDLERS,
    HISTORY_INLINE_LIMIT,
)
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.core_management import SCHEMES
from history_protocol_case import DOCS, ROOT, protocol, sample, validator
from jsonschema import Draft202012Validator
from pydantic import TypeAdapter


def test_history_publication_is_exact():
    service = tomllib.loads((ROOT / "core-abilities.toml").read_text())
    old = tomllib.loads((ROOT / "core-management.toml").read_text())
    legacy = old["providers"][service["id"]]["schemes"]["agent"]
    current = service["schemes"]["agent"]
    runtime = next(s for s in SCHEMES if s["name"] == "agent")
    for scheme in (current, legacy, runtime):
        assert scheme["contract"] == "ghrah.core.agent/v1"
        assert {a for a in scheme["actions"] if a.startswith("agent_history_")} == set(HISTORY)
    assert len(HISTORY) == 4
    assert {p.stem for p in DOCS.glob("agent_history_*.yaml")} == set(HISTORY)
    distribution = tomllib.loads((ROOT.parent / "examples/ghrah/distribution.toml").read_text())
    binding = distribution["services"][service["id"]]["bindings"]["agent"]
    assert "payload_page" not in runtime["actions"]
    assert (HISTORY_FRAGMENT_SIZE, HISTORY_INLINE_LIMIT) == (16_000, 32_000)
    registry = runpy.run_path(str(ROOT / "tools/history_handlers.py"))["handlers"]()
    notes = yaml.safe_load((ROOT / "tools/history_notes.yaml").read_text())["actions"]
    assert registry.keys() == notes.keys() == HISTORY_HANDLERS.keys()
    for name, entry in registry.items():
        doc = protocol(name)
        handler = HISTORY_HANDLERS[name]
        assert entry["handler"] is handler
        assert doc["action"] == name and doc["format"] == "ghrah-action/v1"
        assert doc["service"] == service["id"] and doc["scheme"] == runtime["name"]
        assert doc["contract"] == current["contract"] and doc["kind"] == "query"
        assert doc["description"] == inspect.getdoc(handler)
        assert doc["http"] == [] and doc["context"] == ["principal"]
        assert binding["scheme"] == doc["scheme"] and binding["path"] in doc["preconditions"][0]
        assert all(doc[key] == value for key, value in notes[name].items())
        for direction, mode in (("input", "validation"), ("output", "serialization")):
            schema = doc[direction]
            Draft202012Validator.check_schema(schema)
            assert schema == TypeAdapter(entry[direction]).json_schema(mode=mode)
        validator(name, "input").validate(doc["example"])
        params = inspect.signature(handler).parameters
        props = doc["input"]["properties"]
        assert set(props) == (params.keys() - {"self"}) | {"offset"}
        assert props["offset"]["default"] == 0
        for key, p in params.items():
            if key == "self":
                continue
            assert (key in doc["input"]["required"]) == (p.default is p.empty)
            if p.default is not p.empty:
                assert props[key]["default"] == p.default


@pytest.mark.parametrize("action", HISTORY)
def test_client_constraints(action):
    check = validator(action, "input")
    body = protocol(action)["example"]
    for extra in (
        {"offset": 0},
        {"through": None},
        {"through": 0},
        {"through": 2**63 - 1, "offset": 16000},
    ):
        check.validate(body | extra)
    for extra in (
        {"principal": "other"},
        {"agent_id": "invalid/id"},
        {"agent_id": "id\n"},
        {"through": False},
        {"through": -1},
        {"through": 2**63},
        {"offset": -16000},
        {"offset": 16000},
        {"offset": 16000, "through": None},
        {"offset": 1, "through": 1},
        {"offset": True},
        {"other": 1},
    ):
        assert not check.is_valid(body | extra)
    if action == "agent_history_events":
        for key, value in (
            ("limit", 0),
            ("limit", 101),
            ("limit", True),
            ("after", -1),
            ("after", 2**63),
        ):
            assert not check.is_valid(body | {key: value})
    if action == "agent_history_state":
        check.validate(body | {"node_id": None})
        assert not check.is_valid(body | {"node_id": ""})
    if action == "agent_history_iteration":
        for value in (-1, False, 2**63):
            assert not check.is_valid(body | {"iteration": value})
    out = validator(action, "output")
    fragment = {"through": 1, "offset": 0, "json_fragment": "{", "next_offset": 16000}
    out.validate(fragment)
    for extra in ({"offset": 1}, {"next_offset": 0}, {"json_fragment": "x" * 16001}, {"extra": 1}):
        assert not out.is_valid(fragment | extra)


async def _read(provider, doc, query):
    action = doc["action"]
    chunks = []
    while True:
        validator(action, "input").validate(query)
        reply = await provider.invoke("owner", action, query, permissions={action})
        assert reply.reported_effect == "NO_EFFECT"
        page = reply.value
        validator(action, "output").validate(page)
        if "json_fragment" not in page:
            assert not chunks
            return page, 0
        assert page["offset"] == query.get("offset", 0)
        assert page["through"] == query.get("through", page["through"])
        chunks.append(page["json_fragment"])
        if page["next_offset"] is None:
            body = json.loads("".join(chunks))
            validator(action, "output").validate(body)
            assert body["through"] == page["through"] and "json_fragment" not in body
            return body, len(chunks)
        assert page["next_offset"] == page["offset"] + len(chunks[-1])
        query = query | {"through": page["through"], "offset": page["next_offset"]}


async def test_yaml_client_reads_real_provider(tmp_path):
    async with sample(tmp_path / "history.db") as (core, provider, agents):
        for action in HISTORY:
            doc = protocol(action)
            method = HISTORY_HANDLERS[action]
            for index, ids in enumerate(agents):
                query = {k: ids.get(k, v) for k, v in doc["example"].items()}
                if "limit" in query:
                    query["limit"] = 100
                with patch.object(
                    type(core.history), method.__name__, autospec=True, side_effect=method
                ) as read:
                    actual, parts = await _read(provider, doc, query)
                    assert read.call_count == max(1, parts)
                    assert all(call.args[0] is core.history for call in read.call_args_list)
                assert actual == method(core.history, **query)
                if index == 0 or action == "agent_history_turn":
                    assert not parts
                else:
                    assert parts > 1
                if actual.get("next_after") is not None:
                    more = query | {"after": actual["next_after"], "through": actual["through"]}
                    last, _ = await _read(provider, doc, more)
                    assert last["next_after"] is None
                    assert last["events"][0]["position"] > actual["next_after"]
                    assert last["events"][-1]["position"] == actual["through"]
            for caller, changes, expected in (
                ("other", {}, "AGENT_NOT_FOUND"),
                ("owner", {"principal": "owner"}, "INVALID_ARGUMENT"),
                ("owner", {"offset": 16000}, "INVALID_ARGUMENT"),
                ("owner", {"through": True}, "INVALID_ARGUMENT"),
            ):
                with pytest.raises(CoreError) as err:
                    await provider.invoke(caller, action, query | changes, permissions={action})
                assert err.value.code == expected and expected in doc["errors"]
