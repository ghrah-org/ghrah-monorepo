"""固定执行代证据导出的分页、归属与错误边界测试。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from ghrah.ability_authority import AbilityAuthority
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction
from ghrah.legacy.persistence.schema import initialize_database

AGENT = "a" * 32
BRANCH = "b" * 32
PROJECT = "p" * 32


def _package() -> SimpleNamespace:
    digest = "sha256:" + "c" * 64
    return SimpleNamespace(
        problem=None,
        digest=digest,
        files={"skills/demo/SKILL.md": digest},
        origin="installed",
        full_name="demo.skill",
        version="1.0.0",
        read=lambda path: b"# Demo\n",
    )


def _database(tmp_path):
    core = tmp_path / "core.sqlite3"
    with closing(sqlite3.connect(core)) as db, db:
        db.execute("PRAGMA foreign_keys = OFF")
        initialize_database(db)
        with transaction(db):
            db.execute(
                "INSERT INTO messages(message_id,sender_id,sender_is_agent,text,kind) "
                "VALUES ('incoming','user',0,'请修复错误','request')"
            )
            db.execute(
                "INSERT INTO messages(message_id,sender_id,sender_is_agent,sender_branch_id,"
                "text,kind,reply_to) VALUES ('reply',?,1,?,'已修复','response','incoming')",
                (AGENT, BRANCH),
            )
            db.execute(
                "INSERT INTO room_message_links(message_id,project_id,room_id) "
                "VALUES ('incoming',?,'room')",
                (PROJECT,),
            )
            db.execute(
                "INSERT INTO deliveries(sequence,delivery_id,message_id,agent_id,branch_id,state,"
                "instance_id,submitted_at,started_at,finished_at,execution_generation,"
                "reply_message_id) "
                "VALUES (1,'delivery','incoming',?,?,'completed','inst','2026-01-01T00:00:00Z',"
                "'2026-01-01T00:00:01Z','2026-01-01T00:00:05Z',2,'reply')",
                (AGENT, BRANCH),
            )
            db.execute("INSERT INTO turns(turn_id,delivery_id) VALUES ('turn','delivery')")
            members = [
                {
                    "namespace": "demo",
                    "name": "skill",
                    "version": "1.0.0",
                    "member": "demo.skill.load_skill",
                    "expected": "ignored",
                    "axes": {"visible": True, "bind": False},
                },
                {
                    "namespace": "hidden",
                    "name": "other",
                    "version": "9.9.9",
                    "member": "hidden.other.hidden",
                    "axes": {"visible": False, "bind": False},
                },
            ]
            db.execute(
                "INSERT INTO turn_applied_abilities(turn_id,members,recorded_at) "
                "VALUES ('turn',?,'2026-01-01T00:00:01Z')",
                (json.dumps(members),),
            )
            db.execute(
                "INSERT INTO action_chain_branches(branch_id,agent_id,name) VALUES (?,?,'main')",
                (BRANCH, AGENT),
            )
            db.execute(
                "INSERT INTO action_chain_nodes(node_id,agent_id,branch_id,kind,recorded_at) "
                "VALUES ('root',?,?,'root','2026-01-01T00:00:00Z')",
                (AGENT, BRANCH),
            )
            for index, kind in enumerate(
                ("turn_started", "tool_requested", "tool_returned", "turn_completed")
            ):
                db.execute(
                    "INSERT INTO action_chain_nodes(node_id,agent_id,branch_id,parent_node_id,"
                    "turn_id,instance_id,kind,recorded_at,execution_generation) "
                    "VALUES (?,?,?,?,?,?,?,?,2)",
                    (
                        f"node-{index}",
                        AGENT,
                        BRANCH,
                        "root" if index == 0 else f"node-{index - 1}",
                        "turn",
                        "inst",
                        kind,
                        f"2026-01-01T00:00:0{index + 1}Z",
                    ),
                )
            calls = [
                ("call-ok", "lookup", '{"q":"x"}', '"found"', None),
                ("call-bad", "write", '{"q":"y"}', '"failed"', "DENIED"),
            ]
            for position, (call_id, tool, arguments, result, error) in enumerate(calls):
                db.execute(
                    "INSERT INTO managed_tool_calls(turn_id,model_step,position,call_id,tool_name,"
                    "arguments,visible_text,model_generation,model_instance_id,"
                    "configuration_node_id,execution_generation,state,result,error_code) "
                    "VALUES ('turn',1,?,?,?,?,'',1,'inst','node-0',2,'returned',?,?)",
                    (position, call_id, tool, arguments, result, error),
                )
    authority = AbilityAuthority(
        str(tmp_path / "authority.sqlite3"), packages=[_package()], core_database=str(core)
    )
    return authority, core


def _source(**changes):
    source = {
        "project_id": PROJECT,
        "agent_id": AGENT,
        "branch_id": BRANCH,
        "execution_generation": 2,
        "through_turn_id": "turn",
        "protocol": "ghrah.evidence/v1",
    }
    source.update(changes)
    return source


def test_evidence_pages_are_stable_and_attribution_is_exact(tmp_path):
    """证据分页不重不漏，只归属真实权威版本，工具结果区分成功与错误。"""
    authority, _ = _database(tmp_path)
    try:
        first = authority.evidence_read(source=_source(), limit=2)
        assert [item["seq"] for item in first["items"]] == [1, 2]
        assert first["complete"] is False and first["next_cursor"]
        second = authority.evidence_read(source=_source(), cursor=first["next_cursor"], limit=500)
        items = first["items"] + second["items"]
        assert [item["seq"] for item in items] == list(range(1, 7))
        assert second["complete"] is True and second["next_cursor"] is None
        assert [item["kind"] for item in items] == [
            "message",
            "tool_call",
            "tool_result",
            "tool_call",
            "tool_result",
            "message",
        ]
        assert items[0]["role"] == "user" and items[0]["text"] == "请修复错误"
        assert items[2]["status"] == "ok" and items[2]["output_text"] == "found"
        assert items[4]["status"] == "error" and items[4]["error_code"] == "DENIED"
        version = authority.version_list()["versions"][0]
        assert items[-1]["applied_members"] == [
            {
                "ability_version_id": version["version_id"],
                "digest": version["digest"],
                "member": "demo.skill.load_skill",
            }
        ]
        again = authority.evidence_read(source=_source(), limit=2)
        assert again == first
    finally:
        authority.close()


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"execution_generation": 0}, "INVALID_ARGUMENT"),
        ({"protocol": "other"}, "NOT_SUPPORTED"),
        ({"project_id": "q" * 32}, "EVIDENCE_UNAVAILABLE"),
        ({"execution_generation": 3}, "EVIDENCE_UNAVAILABLE"),
        ({"through_turn_id": "missing"}, "EVIDENCE_UNAVAILABLE"),
    ],
)
def test_evidence_rejects_wrong_source_without_falling_back_to_latest(tmp_path, changes, code):
    """来源、执行代或项目不匹配时明确失败。"""
    authority, _ = _database(tmp_path)
    try:
        with pytest.raises(CoreError) as caught:
            authority.evidence_read(source=_source(**changes))
        assert caught.value.code == code
    finally:
        authority.close()


def test_evidence_cursor_is_bound_to_its_source(tmp_path):
    """其他来源或不完整游标不可复用。"""
    authority, _ = _database(tmp_path)
    try:
        cursor = authority.evidence_read(source=_source(), limit=1)["next_cursor"]
        with pytest.raises(CoreError) as caught:
            authority.evidence_read(
                source=_source(through_turn_id="turn", execution_generation=2), cursor="bad"
            )
        assert caught.value.code == "INVALID_CURSOR"
        assert cursor
    finally:
        authority.close()


def test_unavailable_without_core_database(tmp_path):
    """未装配执行库时显式不可用。"""
    authority = AbilityAuthority(str(tmp_path / "authority.sqlite3"))
    try:
        with pytest.raises(CoreError) as caught:
            authority.evidence_read(source=_source())
        assert caught.value.code == "EVIDENCE_UNAVAILABLE"
    finally:
        authority.close()
