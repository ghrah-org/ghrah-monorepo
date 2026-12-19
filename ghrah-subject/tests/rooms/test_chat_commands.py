"""对照公开协议检查三条命令的访问边界、答案与远端证据。"""

from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from ghrah_kernel.kernel_client import CallResult
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.storage import open_database
from jsonschema import Draft202012Validator

from .conftest import Sample
from .host import BROWSER, SubjectHarness

SEND = "room_chat_send"
RESPOND = "room_human_input_respond"
ARCHIVE = "room_chat_archive_history"
SCHEMAS = Path(__file__).resolve().parents[2] / "protocol/subject/project"


def _contract(action: str, body: dict, result: dict) -> None:
    """样例、实际请求和公开回包都必须满足对应动作的声明。"""
    spec = yaml.safe_load((SCHEMAS / f"{action}.yaml").read_text())
    assert spec["kind"] == "command"
    for example in spec["output"]["examples"]:
        Draft202012Validator(spec["output"]).validate(example)
    for key, value in [("input", spec["example"]), ("input", body), ("output", result)]:
        Draft202012Validator.check_schema(spec[key])
        Draft202012Validator(spec[key]).validate(value)


async def test_blocks_and_address(host: SubjectHarness, sample: Sample) -> None:
    """拒绝跨室及种类不符的附件，未通过校验时不留下预留。"""
    file = {"type": "file", "attachment_id": "f" * 32}
    text = {"type": "text", "text": "附件说明"}
    with open_database(sample.path) as db:
        db.execute(
            "INSERT INTO room_attachments VALUES (?,?,?,'a.txt','text/plain',1,?)",
            ("f" * 32, sample.project, sample.room, b"a"),
        )
    body = {**sample.target, "branch_id": sample.branch, "client_request_id": "blocks"}
    async with host.running():
        await host.join()
        await host.join(scope={**sample.target, "room_id": sample.other})
        for params in [
            {"blocks": []},
            {"text": "消息", "agent_ids": [sample.agent]},
            {"blocks": [text] * 9},
            {"blocks": [{**text, "text": " "}]},
            {"blocks": [file], "text": "重复"},
            {"blocks": [{**file, "type": "image"}]},
            {"blocks": [{**file, "path": "/private"}]},
            {"text": "消息", "allow_new": True},
            {"text": "消息", "purpose": "targeted"},
            {"text": "消息", "target_turn_id": "x"},
            {"text": "消息", "purpose": "targeted", "target_turn_id": "x/y"},
        ]:
            await host.request(SEND, {**body, **params}, error="INVALID_ARGUMENT")
        await host.request(
            SEND, {**body, "room_id": sample.other, "blocks": [file]}, error="NOT_FOUND"
        )
        assert not host.rows("SELECT * FROM room_turns")
        message = {**body, "blocks": [text] * 7 + [file]}
        receipt = await host.request(SEND, message, changed=True, calls=["room_message_append"])
        _contract(SEND, message, receipt)
        for params in (
            {"branch_id": None},
            {"branch_id": "a" * 32},
            {"room_id": sample.other},
            {"agent_id": sample.outsider},
        ):
            await host.request(SEND, {**message, **params}, error="IDEMPOTENCY_CONFLICT")
        await host.request(
            SEND,
            {**message, "blocks": [file]},
            error="IDEMPOTENCY_CONFLICT",
            calls=["room_message_append"],
        )
        assert host.rows("SELECT message_id FROM room_turns") == [(receipt["message_id"],)]


async def test_wait_identity_and_disabled_feature(host: SubjectHarness, sample: Sample) -> None:
    """按项目、室、成员和功能开关校验，错误等待号由 Core 复核。"""
    args = {**sample.target, "request_id": "missing", "answers": None}
    async with host.running():
        await host.request(RESPOND, args, error="ACCESS_DENIED")
        await host.join()
        await host.request(RESPOND, args, calls=["room_input_respond"], error="NOT_FOUND")
        for change in [
            {"kind": "other"},
            {"generation": 1},
            {"request_id": ""},
            {"request_id": "a/b"},
            {"answers": {"approve": True}},
            {"kind": "operation_request"},
            {"kind": "workspace_shell", "answers": {"approve": 1}},
            {"kind": "workspace_write", "answers": {"approve": True, "reason": None}},
            {"answers": [{"id": "q", "selected": [], "other": None}]},
            {"answers": [{"id": "q", "text": "a", "private": True}]},
        ]:
            await host.request(RESPOND, {**args, **change}, error="INVALID_ARGUMENT")
        await host.request(RESPOND, {**args, "project_id": sample.foreign}, error="NOT_FOUND")
        await host.request(
            ARCHIVE, {**sample.scope, "project_id": sample.foreign}, error="NOT_FOUND"
        )
        await host.request(
            "room_member_remove",
            {**sample.target, "expected_revision": 1},
            changed=True,
            revision=1,
        )
        await host.request(RESPOND, args, error="ROOM_READ_ONLY")
        await host.request(ARCHIVE, {**sample.scope, "through": "0"}, error="INVALID_ARGUMENT")
    async with host.running(chat=False):
        path = f"/projects/{sample.project}/rooms/{sample.room}"
        await host.request(
            RESPOND,
            {"agent_id": sample.agent, "request_id": "wait", "answers": None},
            path=path,
            error="ACCESS_DENIED",
        )


@pytest.mark.parametrize(
    ("kind", "answers", "status"),
    [
        ("ask", None, "cancelled"),
        (
            "ask",
            [
                {"id": "t", "text": "答复"},
                {"id": "q", "selected": ["a"]},
                {"id": "o", "selected": [], "other": "补充"},
            ],
            "responded",
        ),
        ("operation_request", {"approve": False, "reason": "取消操作"}, "responded"),
        ("workspace_write", {"approve": True}, "expired"),
        ("workspace_shell", {"approve": False}, "orphaned"),
    ],
)
async def test_answer_formats(
    host: SubjectHarness, sample: Sample, kind: str, answers: object, status: str
) -> None:
    """保留答案字段是否出现的语义，回包只公开等待号和结算状态。"""
    body = {**sample.target, "request_id": "wait.1", "answers": answers, "kind": kind}
    expected = {"request_id": "wait.1", "status": status}
    async with host.running():
        await host.join()

        def reply(result: CallResult) -> CallResult:
            """用结算回执替换缺失等待的错误，覆盖不同终态。"""
            return replace(
                result,
                value={**expected, "private": "hidden"},
                error=None,
                effect_evidence="PROVIDER_REPORTED_EFFECT",
            )

        host.caller.wait.side_effect = reply
        value = await host.request(RESPOND, body, changed=True, calls=["room_input_respond"])
        assert value == expected and host.caller.invoke.call_args.args[2] == body
        _contract(RESPOND, body, value)
        assert not host.rows("SELECT * FROM room_turns")


@pytest.mark.parametrize("action", [ARCHIVE, RESPOND])
async def test_result_evidence(host: SubjectHarness, sample: Sample, action: str) -> None:
    """无效果、超时以及已提交但地址不符的回执不可混用。"""
    async with host.running():
        await host.join()
        body = sample.scope
        if action == ARCHIVE:
            value = await host.request(action, body, calls=["room_history_archive"])
            assert value == {"changed": False}
            _contract(action, body, value)
            bad = {"changed": True, "room_id": sample.other}
        else:
            body = {**sample.target, "request_id": "q1", "answers": None}
            bad = {"request_id": "q2", "status": "cancelled"}
        host.caller.wait.side_effect = TimeoutError
        with pytest.raises(ProviderFault) as exc:
            await host.invoke(BROWSER, action, body)
        assert (exc.value.code, exc.value.effect) == ("CORE_UNAVAILABLE", "UNKNOWN")
        host.caller.wait.side_effect = lambda reply: replace(
            reply, error=None, value=bad, effect_evidence="PROVIDER_REPORTED_EFFECT"
        )
        with pytest.raises(ProviderFault) as exc:
            await host.invoke(BROWSER, action, body)
        assert (exc.value.code, exc.value.effect) == ("CORE_UNAVAILABLE", "UNKNOWN")
        assert host.rows("SELECT revision,archived FROM rooms WHERE room_id=?", sample.room) == [
            (1, 0)
        ]
        assert not host.rows("SELECT * FROM room_turns")
