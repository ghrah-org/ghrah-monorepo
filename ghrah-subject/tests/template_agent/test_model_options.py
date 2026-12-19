"""从历史修订、冻结意图、Core 实例到真实受管模型请求。"""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from agentconf import AgentsConfig
from aiohttp import web
from ghrah.agents.model_options import ModelOptions
from ghrah_subject.adapters.persistence.creation_store import SQLiteCreationStore
from ghrah_subject.agent_runtime.endpoint_options import CHAT, MESSAGES, RESPONSES, model_parameters
from ghrah_subject.agent_runtime.settings import ConfigurationError
from ghrah_subject.entity.common import SubjectError
from ghrah_subject.routing.template_models import encode
from project_execution_fixture import model_edition
from template_fixture import TemplateFixture
from test_project_execution import _edition, _wait_delivery


def _accept(creation, **patch):
    db, request = creation
    TemplateFixture(db).update(template_id=request.template_id, expected_revision=2, config=patch)
    return SQLiteCreationStore(db).accept("owner", replace(request, template_revision=3)).intent


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, {}),
        ({}, {}),
        ({"temperature": None, "extra_params": {}, "max_tokens": None}, {}),
        (
            {"temperature": 0, "top_p": 0, "max_tokens": 1},
            {"temperature": 0, "top_p": 0, "max_output_tokens": 1},
        ),
        (
            {"temperature": 2, "top_p": 1, "top_k": 2**31 - 1},
            {"temperature": 2, "top_p": 1, "top_k": 2**31 - 1},
        ),
        ({"max_output_tokens": 2**31 - 1, "max_tokens": None}, {"max_output_tokens": 2**31 - 1}),
        ({"max_output_tokens": 32, "max_tokens": 32}, {"max_output_tokens": 32}),
    ],
)
def test_sparse_creation_payload_round_trips_without_changing_old_keys(creation, value, expected):
    db, _ = creation
    intent = _accept(
        creation,
        model={"model_overrides": value},
        context_policy={
            "window": {},
            "overrides": {"include_turn_number": False, "persistence": {}},
        },
    )
    payload = encode(intent.payload)
    assert ("model_options" in payload) == bool(expected)
    assert payload.get("model_options", {}) == expected
    assert ModelOptions.validate_wire(expected).model_dump(exclude_none=True) == expected
    assert SQLiteCreationStore(db).load_pending(intent.payload.request_id) == intent
    assert json.loads(db.execute("SELECT payload FROM agent_creations").fetchone()[0]) == payload


@pytest.mark.parametrize(
    "overrides, field",
    [
        ({"temperature": True}, "temperature"),
        ({"temperature": -0.01}, "temperature"),
        ({"temperature": 2.1}, "temperature"),
        ({"top_p": False}, "top_p"),
        ({"top_p": 1.01}, "top_p"),
        ({"top_k": 0}, "top_k"),
        ({"top_k": True}, "top_k"),
        ({"top_k": 1.0}, "top_k"),
        ({"top_k": 2**31}, "top_k"),
        ({"max_tokens": False}, "max_tokens"),
        ({"max_output_tokens": "32"}, "max_output_tokens"),
        ({"max_output_tokens": 2**31}, "max_output_tokens"),
        ({"max_output_tokens": 1, "max_tokens": True}, "max_tokens"),
        ({"max_output_tokens": 1, "max_tokens": 2}, "max_tokens"),
        ({"extra_params": {"private": "secret"}}, "extra_params"),
        ({"unknown": False}, "unknown"),
    ],
)
def test_invalid_options_preserved_in_template_but_never_accepted(creation, overrides, field):
    db, request = creation
    with pytest.raises(SubjectError, match=field) as error:
        _accept(creation, model={"model_overrides": overrides})
    assert error.value.code == "TEMPLATE_CONFIG_UNSUPPORTED" and "secret" not in str(error.value)
    assert not db.execute("SELECT 1 FROM agent_creations").fetchall()
    assert (
        TemplateFixture(db).get(template_id=request.template_id)["model"]["model_overrides"]
        == overrides
    )


@pytest.mark.parametrize(
    "policy,field",
    [
        ({"window": {"tokens": 1024}}, "window"),
        ({"overrides": {"current_time_at": "user_turn_start"}}, "current_time_at"),
        ({"overrides": {"include_turn_number": True}}, "include_turn_number"),
        ({"overrides": {"persistence": {"compress": False}}}, "persistence"),
        ({"communication_timeout": 2**53}, "communication_timeout"),
        ({"max_iterations": 2**53}, "max_iterations"),
    ],
)
def test_unsupported_policy_rejected_before_acceptance(creation, policy, field):
    db, _ = creation
    with pytest.raises(SubjectError, match=field):
        _accept(creation, context_policy=policy)
    assert not db.execute("SELECT 1 FROM agent_creations").fetchall()


@pytest.mark.parametrize(
    "fmt,values,message",
    [
        (CHAT, {"top_k": 1}, "Top K"),
        (RESPONSES, {"top_k": 1}, "Top K"),
        (MESSAGES, {"temperature": 0, "top_p": 0.2}, "只能选用"),
        (MESSAGES, {"temperature": 1.1}, "最大为 1"),
    ],
)
def test_protocol_constraints_apply_when_endpoint_is_resolved(creation, fmt, values, message):
    intent = _accept(creation, model={"model_overrides": values})
    options = ModelOptions.validate_wire(encode(intent.payload)["model_options"])
    with pytest.raises(ConfigurationError, match=message):
        model_parameters(fmt, options, False)


@pytest.mark.parametrize(
    "fmt,values,wire",
    [
        (CHAT, {}, {}),
        (
            CHAT,
            {"temperature": 0, "top_p": 0, "max_tokens": 96},
            {"temperature": 0, "top_p": 0, "max_completion_tokens": 96},
        ),
        (
            RESPONSES,
            {"temperature": 0.28, "max_output_tokens": 112},
            {"temperature": 0.28, "max_output_tokens": 112},
        ),
        (
            MESSAGES,
            {"top_k": 7, "temperature": 0.28, "max_tokens": 88},
            {"top_k": 7, "temperature": 0.28, "max_tokens": 88},
        ),
        (CHAT, {"top_k": 1}, None),
        (MESSAGES, {"temperature": 0, "top_p": 0.5}, None),
    ],
)
async def test_selected_revision_reaches_managed_model(tmp_path, fmt, values, wire):
    received = []

    async def infer(request):
        received.append(await request.json())
        return web.json_response(
            {
                CHAT: {"choices": [{"message": {"content": "答"}}]},
                RESPONSES: {
                    "output": [
                        {"type": "message", "content": [{"type": "output_text", "text": "答"}]}
                    ]
                },
                MESSAGES: {"content": [{"type": "text", "text": "答"}]},
            }[fmt]
        )

    app = web.Application()
    route = {CHAT: "chat/completions", RESPONSES: "responses", MESSAGES: "messages"}[fmt]
    app.router.add_post("/v1/" + route, infer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        with AgentsConfig(tmp_path / "agentconf.db") as config:
            config.create_model_endpoint("test-provider", "selected", "test-model", fmt)
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            pid = (await call("project/project-create", {"request_id": "p", "name": "项目"}))[
                "project_id"
            ]
            model = {"endpoint_name": "selected", "model_overrides": values}
            template = await call(
                "agent-templates/create",
                {
                    "request_id": "t",
                    "config": {
                        "metadata": {"namespace": "test", "name": "author"},
                        "model": model,
                        "prompt": {"system_prompt": "第一版"},
                        "available_members": [
                            {
                                "namespace": "ghrah",
                                "name": "core",
                                "member": "ghrah.core.conversation",
                                "version": "0.1.0",
                            }
                        ],
                    },
                },
            )
            tid = template["template_id"]
            await call(
                "agent-templates/update",
                {
                    "template_id": tid,
                    "expected_revision": 1,
                    "config": {
                        "model": {
                            "endpoint_name": "future",
                            "model_overrides": {"temperature": 1.7},
                        }
                    },
                },
            )
            old = await call("agent-templates/get", {"template_id": tid, "revision": 1})
            assert old["model"] == model and not old["is_latest"]
            args = dict(
                request_id="a", name="作者", template_id=tid, template_revision=1, project_id=pid
            )
            command = "project/project-agent-"
            agent = await call(command + "create", args)
            scope = dict(project_id=pid, agent_id=agent["agent_id"])
            expected = values.copy()
            if "max_tokens" in expected:
                expected["max_output_tokens"] = expected.pop("max_tokens")
            detail = await call(command + "get", scope)
            assert detail["core"]["model_endpoint"] == "selected"
            assert {
                k: v for k, v in detail["core"]["model_options"].items() if v is not None
            } == expected
            with (
                closing(sqlite3.connect(tmp_path / "subject/project.sqlite3")) as db,
                closing(sqlite3.connect(database)) as core,
            ):
                raw = db.execute("SELECT payload FROM agent_creations").fetchone()[0]
                assert json.loads(raw).get("model_options", {}) == expected
                snapshot = json.loads(
                    core.execute("SELECT config FROM agent_instances").fetchone()[0]
                )
                saved = {
                    k: v
                    for k, v in snapshot["model_overrides"].items()
                    if v is not None and k != "extra_params"
                }
                assert saved == {
                    ("max_tokens" if k == "max_output_tokens" else k): v
                    for k, v in expected.items()
                }
                assert await call(command + "create", args) == agent
                assert db.execute("SELECT payload FROM agent_creations").fetchall() == [(raw,)]
                assert core.execute("SELECT count(*) FROM agent_creations").fetchone() == (1,)
            room = await call(
                "project/room-create", dict(project_id=pid, name="室", request_id="r")
            )
            branch = await call(
                command + "branch-create", dict(**scope, request_id="b", name="分支")
            )
            address = dict(**scope, room_id=room["room_id"], branch_id=branch["branch_id"])
            await call("project/room-member-add", {**address, "expected_revision": 0})
            await call(command + "start", scope)
            result = await call(
                "/api/project-room/messages", {**address, "client_request_id": "turn", "text": "问"}
            )
            await _wait_delivery(
                database,
                result["deliveries"][0]["delivery_id"],
                "completed" if wire is not None else "failed",
            )
            if wire is None:
                assert not received
                return
            (body,) = received
            assert body["model"] == "test-model"
            assert {
                k: body[k]
                for k in (
                    "top_p",
                    "top_k",
                    "temperature",
                    "max_output_tokens",
                    "max_completion_tokens",
                    "max_tokens",
                )
                if k in body
            } == wire
    finally:
        await runner.cleanup()
