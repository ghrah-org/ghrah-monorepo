"""目录只读、截止时间、分页异常和资源释放。"""

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest
import yaml
from ghrah_subject.adapters.agentconf import LocalEndpoints
from ghrah_subject.adapters.kernel import ability_catalog
from ghrah_subject.bootstrap.composition import compose_templates
from ghrah_subject.entity.common import CallContext, SubjectError
from ghrah_subject.serialization import encode
from jsonschema import Draft202012Validator

CTX = CallContext("observer", "/browser", "call", None)


def _remote(*values):
    caller = AsyncMock()
    caller.open.return_value = "handle"
    caller.invoke.side_effect = [f"ref-{n}" for n in range(len(values))]
    caller.wait.side_effect = [
        value
        if isinstance(value, Exception)
        else SimpleNamespace(error=None, delivery_status="DELIVERED", value=value)
        for value in values
    ]
    dispatcher = compose_templates(
        None, caller, database=None, agentconf="/remote", formats=["llm"], abilities="/core"
    )
    return caller, dispatcher


async def test_catalog_results_match_exported_wire_shapes():
    group = {
        "namespace": "demo",
        "name": "tool",
        "full_name": "demo.tool",
        "ability_type": "external",
        "versions": [{"version": "1.0"}],
    }
    member = {
        "package": "demo.tool",
        "version": "1.0",
        "member": "run",
        "description": "运行",
        "kind": "operation",
    }
    _, dispatcher = _remote(
        {"items": [{"name": "llm"}], "next_cursor": None},
        {"groups": [group]},
        {"items": [member], "next_cursor": None},
    )
    for action in ("template_endpoints", "template_member_options"):
        result = encode(await dispatcher.invoke(CTX, action, {}))
        assert result["items"]
        path = (
            Path(__file__).resolve().parents[2]
            / "protocol/subject/agent-templates"
            / f"{action}.yaml"
        )
        Draft202012Validator(yaml.safe_load(path.read_text())["output"]).validate(result)


@pytest.mark.parametrize(
    "pages",
    [
        [{"groups": []}, *[{"items": [], "next_cursor": {"i": 1}}] * 2],
        [
            {"groups": []},
            {"items": [], "next_cursor": {"i": 1}},
            {"items": [], "next_cursor": {"i": 2}},
        ],
        [{"groups": []}, {"items": [], "next_cursor": ""}],
        [{"groups": []}, {"items": [{"member": True}], "next_cursor": None}],
        [{"groups": None}],
        [{"groups": []}, OSError("unavailable")],
    ],
)
async def test_bad_page_or_nonterminating_directory_always_closes(monkeypatch, pages):
    monkeypatch.setattr(ability_catalog, "MAX_LIST_PAGES", 2)
    caller, dispatcher = _remote(*pages)
    with pytest.raises(SubjectError) as exc:
        await dispatcher.invoke(CTX, "template_member_options", {})
    assert exc.value.code == "PROVIDER_UNAVAILABLE"
    assert caller.close.await_args_list == [
        *[call(f"ref-{n}") for n in range(len(pages))],
        call("handle"),
    ]


async def test_remote_projects_only_names_and_never_switches_source(monkeypatch):
    local = AsyncMock()
    monkeypatch.setattr(LocalEndpoints, "names", local)
    caller, dispatcher = _remote(
        {"items": [{"name": "alpha", "profile": {"key": "secret"}}], "next_cursor": "alpha"},
        OSError(),
        {"items": [], "next_cursor": "alpha"},
    )
    assert encode(await dispatcher.invoke(CTX, "template_endpoints", {})) == {
        "items": ["alpha"],
        "next_cursor": "alpha",
    }
    caller.invoke.assert_awaited_once_with(
        "handle", "model_endpoint_names", {"api_formats": ["llm"]}, deadline=None
    )
    for _ in range(2):
        with pytest.raises(SubjectError) as exc:
            await dispatcher.invoke(CTX, "template_endpoints", {"cursor": "alpha"})
        assert exc.value.code == "PROVIDER_UNAVAILABLE"
    local.assert_not_awaited()
    assert caller.close.await_count == 6


@pytest.mark.parametrize("cancel", [True, False])
async def test_wait_timeout_or_cancellation_releases_both_references(cancel):
    started = asyncio.Event()

    async def block(_):
        started.set()
        await asyncio.Event().wait()

    caller, dispatcher = _remote({})
    caller.wait = AsyncMock(side_effect=block)
    deadline = asyncio.get_running_loop().time() + (10 if cancel else 0.1)
    task = asyncio.create_task(
        dispatcher.invoke(replace(CTX, deadline=deadline), "template_endpoints", {})
    )
    await asyncio.wait_for(started.wait(), 1)
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else SubjectError) as exc:
        await task
    if not cancel:
        assert exc.value.code == "PROVIDER_UNAVAILABLE"
    assert caller.invoke.await_args.kwargs["deadline"] == deadline
    assert caller.close.await_args_list == [call("ref-0"), call("handle")]


async def test_expired_request_does_not_open_catalog():
    caller, dispatcher = _remote()
    with pytest.raises(SubjectError):
        await dispatcher.invoke(replace(CTX, deadline=0), "template_member_options", {})
    caller.open.assert_not_awaited()
