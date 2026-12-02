# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""M1 会话轨迹重建的最小验收测试。

测试只使用本地临时 sqlite，不联网、不调用模型、不执行任何包内代码。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from ghrah.subject.evolution.core import (
    BranchNotFoundError,
    PackageWriteError,
    SessionNotFoundError,
    SourceSchemaError,
    inspect_source,
    list_sessions,
    normalize_session,
)
from ghrah.subject.evolution.core.domain.ids import trajectory_id

SCHEMA = """
CREATE TABLE sessions (
    session_id TEXT PRIMARY KEY,
    agent_name TEXT NOT NULL,
    name TEXT,
    root_node_id TEXT,
    active_branch_id TEXT,
    lifecycle TEXT,
    origin_agent_name TEXT,
    origin_session_id TEXT,
    origin_node_id TEXT,
    system_prompt TEXT,
    created_at TEXT,
    updated_at TEXT,
    metadata TEXT
);
CREATE TABLE branches (
    branch_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    name TEXT,
    head_node_id TEXT,
    lifecycle TEXT,
    parent_branch_id TEXT,
    fork_point_node_id TEXT,
    created_at TEXT,
    metadata TEXT
);
CREATE TABLE nodes (
    id TEXT PRIMARY KEY,
    parent_id TEXT,
    agent_name TEXT NOT NULL,
    session_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    iteration INTEGER NOT NULL,
    created_on_branch_id TEXT NOT NULL,
    is_snapshot INTEGER NOT NULL,
    ability_names TEXT NOT NULL,
    agent_state TEXT NOT NULL,
    messages_delta TEXT NOT NULL,
    messages_snapshot TEXT,
    action_results TEXT NOT NULL,
    metadata TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE mm_deliveries (
    seq INTEGER PRIMARY KEY,
    delivery_id TEXT,
    message_id TEXT,
    recipient_id TEXT,
    state TEXT,
    attempts INTEGER,
    error TEXT,
    consumed_node_id TEXT,
    last_node_id TEXT,
    target_session_id TEXT
);
CREATE TABLE ability_tools (
    project TEXT,
    agent TEXT,
    name TEXT,
    alias TEXT,
    member TEXT,
    grant_revision INTEGER,
    revision INTEGER
);
CREATE TABLE ability_grants (
    project TEXT,
    agent TEXT,
    alias TEXT,
    instance TEXT,
    members TEXT,
    axes TEXT,
    revision INTEGER,
    source TEXT
);
CREATE TABLE ability_instances (
    project TEXT,
    id TEXT,
    digest TEXT,
    root TEXT,
    revision INTEGER
);
CREATE TABLE ability_versions (
    digest TEXT,
    definition TEXT,
    implementation TEXT
);
CREATE TABLE context_schema (singleton INTEGER PRIMARY KEY, version INTEGER);
CREATE TABLE ability_tree_schema (version INTEGER);
"""


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _create_source(tmp_path: Path, *, context_version: int = 3) -> Path:
    path = tmp_path / "action-chains.sqlite3"
    connection = sqlite3.connect(path)
    try:
        connection.executescript(SCHEMA)
        connection.execute(
            "insert into context_schema (singleton, version) values (1, ?)",
            (context_version,),
        )
        connection.execute("insert into ability_tree_schema (version) values (5)")
        connection.execute(
            "insert into sessions (session_id, agent_name, name, root_node_id, "
            "active_branch_id, lifecycle, system_prompt, created_at) "
            "values ('s1', 'a1', 'Session 1', 'n0', 'b1', 'open', '你是测试助理。', "
            "'2026-11-24T07:00:48+00:00')"
        )
        connection.execute(
            "insert into branches (branch_id, session_id, name, head_node_id, lifecycle, "
            "created_at) values ('b1', 's1', 'main', 'n3', 'open', "
            "'2026-11-24T07:00:48+00:00')"
        )
        _insert_node(
            connection,
            node_id="n0",
            parent_id=None,
            iteration=0,
            snapshot=True,
            ability_names=["init"],
            delta=[],
            snapshot_messages=[
                {"role": "system", "content_blocks": [{"type": "text", "text": "你是测试助理。"}]}
            ],
            action_results=[],
        )
        _insert_node(
            connection,
            node_id="n1",
            parent_id="n0",
            iteration=1,
            snapshot=False,
            ability_names=["session_info"],
            delta=[
                {
                    "role": "user",
                    "content_blocks": [{"type": "text", "text": "你有哪些能力？"}],
                    "metadata": {"message_id": "m1", "delivery_id": "d1"},
                },
                {
                    "role": "ai",
                    "content_blocks": [
                        {"type": "text", "text": "我先查一下。"},
                        {"type": "tool_call", "id": "c1", "name": "session_info"},
                    ],
                },
                {
                    "role": "tool",
                    "content_blocks": [
                        {
                            "type": "tool_result",
                            "tool_call_id": "c1",
                            "name": "",
                            "content": "{'environment': 'test', 'ok': True}",
                            "success": True,
                        }
                    ],
                },
                {
                    "role": "ai",
                    "content_blocks": [{"type": "text", "text": "我有搜索与查询能力。"}],
                },
            ],
            action_results=[
                {
                    "ability_name": "session_info",
                    "action_result": {"outcome": "success", "data": {"environment": "test"}},
                }
            ],
        )
        _insert_node(
            connection,
            node_id="n2",
            parent_id="n1",
            iteration=2,
            snapshot=False,
            ability_names=["search", "conversation"],
            delta=[
                {
                    "role": "user",
                    "content_blocks": [{"type": "text", "text": "搜索鸣潮最新版本。"}],
                    "metadata": {"message_id": "m2", "delivery_id": "d2"},
                },
                {
                    "role": "ai",
                    "content_blocks": [
                        {
                            "type": "tool_call",
                            "id": "c2",
                            "name": "search",
                            "arguments": {"query": "鸣潮"},
                        }
                    ],
                },
                {
                    "role": "tool",
                    "content_blocks": [
                        {
                            "type": "tool_result",
                            "tool_call_id": "c2",
                            "name": "",
                            "content": "不是 JSON",
                            "success": True,
                        }
                    ],
                },
                {
                    "role": "ai",
                    "content_blocks": [{"type": "text", "text": "找到 2 条结果。"}],
                },
            ],
            action_results=[
                {
                    "ability_name": "search",
                    "action_result": {"outcome": "success", "data": {"hits": 2}},
                }
            ],
        )
        _insert_node(
            connection,
            node_id="n3",
            parent_id="n2",
            iteration=3,
            snapshot=False,
            ability_names=["conversation"],
            delta=[
                {
                    "role": "user",
                    "content_blocks": [{"type": "text", "text": "你说是连续主线，什么意思？"}],
                    "metadata": {"message_id": "m3", "delivery_id": "d3"},
                },
                {
                    "role": "ai",
                    "content_blocks": [{"type": "text", "text": "意思是主线连续更新。"}],
                },
            ],
            action_results=[],
        )
        for seq, (message_id, delivery_id, node_id) in enumerate(
            (("m1", "d1", "n1"), ("m2", "d2", "n2"), ("m3", "d3", "n3")),
            1,
        ):
            connection.execute(
                "insert into mm_deliveries (seq, delivery_id, message_id, recipient_id, "
                "state, attempts, error, consumed_node_id, last_node_id, target_session_id) "
                "values (?, ?, ?, 'a1', 'completed', 1, null, ?, ?, 's1')",
                (seq, delivery_id, message_id, node_id, node_id),
            )
        connection.execute(
            "insert into ability_tools (name, alias, member) values "
            "('session_info', 'core', 'session_info'), ('search', 'web', 'search')"
        )
        connection.execute(
            "insert into ability_grants (alias, instance) values "
            "('core', 'ghrah-core'), ('web', 'web-pkg')"
        )
        connection.execute(
            "insert into ability_instances (id, digest) values "
            "('ghrah-core', 'sha256:aaa'), ('web-pkg', 'sha256:bbb')"
        )
        connection.execute(
            "insert into ability_versions (digest, definition) values (?, ?), (?, ?)",
            (
                "sha256:aaa",
                _json(
                    {
                        "identity": {"namespace": "ghrah", "name": "core", "version": "0.1.0"},
                        "operations": {"session_info": {}},
                    }
                ),
                "sha256:bbb",
                _json(
                    {
                        "identity": {"namespace": "web", "name": "search", "version": "0.2.0"},
                        "operations": {"search": {}},
                    }
                ),
            ),
        )
        connection.commit()
    finally:
        connection.close()
    return path


def _insert_node(
    connection: sqlite3.Connection,
    *,
    node_id: str,
    parent_id: str | None,
    iteration: int,
    snapshot: bool,
    ability_names: list[str],
    delta: list[dict[str, object]],
    action_results: list[dict[str, object]],
    snapshot_messages: list[dict[str, object]] | None = None,
) -> None:
    connection.execute(
        "insert into nodes (id, parent_id, agent_name, session_id, timestamp, iteration, "
        "created_on_branch_id, is_snapshot, ability_names, agent_state, messages_delta, "
        "messages_snapshot, action_results, metadata, created_at) values "
        "(?, ?, 'a1', 's1', ?, ?, 'b1', ?, ?, '{}', ?, ?, ?, ?, ?)",
        (
            node_id,
            parent_id,
            f"2026-11-24T07:0{iteration}:00+00:00",
            iteration,
            1 if snapshot else 0,
            _json(ability_names),
            _json(delta),
            _json(snapshot_messages) if snapshot_messages is not None else None,
            _json(action_results),
            _json({"response_metadata": {"model": "test-model"}}),
            f"2026-11-24 07:0{iteration}:00",
        ),
    )


def test_inspect_and_list_sessions(tmp_path: Path) -> None:
    path = _create_source(tmp_path)
    info = inspect_source(path)
    assert info.context_schema_version == 3
    assert info.ability_tree_schema_version == 5
    assert info.session_count == 1
    assert info.node_count == 4
    sessions = list_sessions(path)
    assert [session.session_id for session in sessions] == ["s1"]
    assert sessions[0].branches[0].branch_id == "b1"


def test_normalize_builds_one_trajectory_and_three_segments(tmp_path: Path) -> None:
    path = _create_source(tmp_path)
    trajectory = normalize_session(path, "s1")
    assert trajectory.session_id == "s1"
    assert trajectory.branch_id == "b1"
    assert trajectory.turn_count == 3
    assert len(trajectory.segments) == 3
    assert [segment.start_turn for segment in trajectory.segments] == [1, 2, 3]
    assert [segment.end_turn for segment in trajectory.segments] == [1, 2, 3]
    assert [segment.kind for segment in trajectory.segments] == ["task", "unknown", "unknown"]
    assert trajectory.segments[0].feedback is None
    assert trajectory.segments[1].feedback == {
        "relation": "unknown",
        "confidence": "low",
        "evidence_turns": [],
    }
    assert trajectory.terminated_by == "user_end"
    assert trajectory.model == "test-model"
    assert trajectory.task_summary == "你有哪些能力？"


def test_tool_result_parsed_and_arguments_default(tmp_path: Path) -> None:
    path = _create_source(tmp_path)
    trajectory = normalize_session(path, "s1")
    assistant = next(
        line
        for line in trajectory.transcript
        if line.role == "assistant" and line.tool_calls and line.tool_calls[0].id == "c1"
    )
    assert assistant.tool_calls[0].name == "session_info"
    assert assistant.tool_calls[0].arguments == {}
    tool = next(line for line in trajectory.transcript if line.tool_call_id == "c1")
    assert tool.tool_name == "session_info"
    assert tool.success is True
    assert tool.data == {"environment": "test"}
    search = next(line for line in trajectory.transcript if line.tool_call_id == "c2")
    assert search.data == {"hits": 2}


def test_abilities_are_attributed(tmp_path: Path) -> None:
    path = _create_source(tmp_path)
    trajectory = normalize_session(path, "s1")
    assert [ability.full_name for ability in trajectory.abilities] == ["ghrah.core", "web.search"]
    core = trajectory.abilities[0]
    assert core.version == "0.1.0"
    assert core.members[0].key == "session_info"
    assert core.members[0].type == "operation"
    assert core.members[0].called == 1
    assert trajectory.surface_source == "registry_current"
    assert trajectory.surface_confidence == "medium"


def test_normalize_attributes_loaded_skill_to_skill_member(tmp_path: Path) -> None:
    path = _create_source(tmp_path)
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "insert into ability_grants (alias, instance) values (?, ?)",
            ("cutter-agent", "cutting-tool-cutter-agent"),
        )
        connection.execute(
            "insert into ability_instances (id, digest) values (?, ?)",
            ("cutting-tool-cutter-agent", "sha256:cutter"),
        )
        connection.execute(
            "insert into ability_versions (digest, definition) values (?, ?)",
            (
                "sha256:cutter",
                _json(
                    {
                        "identity": {
                            "namespace": "cutting-tool",
                            "name": "cutter-agent",
                            "version": "0.4.0",
                        },
                        "skills": {"cutting-tool-requirement": {}},
                    }
                ),
            ),
        )
        data = {
            "full_name": "cutter-agent/cutting-tool-requirement",
            "alias": "cutter-agent",
            "member": "skill/cutting-tool-requirement",
            "version_digest": "sha256:cutter",
            "path": "skills/cutting-tool-requirement/SKILL.md",
        }
        _insert_node(
            connection,
            node_id="n4",
            parent_id="n3",
            iteration=4,
            snapshot=False,
            ability_names=["load_skill"],
            delta=[
                {
                    "role": "user",
                    "content_blocks": [{"type": "text", "text": "按需求技能继续。"}],
                    "metadata": {"message_id": "m4", "delivery_id": "d4"},
                },
                {
                    "role": "ai",
                    "content_blocks": [
                        {
                            "type": "tool_call",
                            "id": "c4",
                            "name": "load_skill",
                            "arguments": {"full_name": "cutter-agent/cutting-tool-requirement"},
                        }
                    ],
                },
                {
                    "role": "tool",
                    "content_blocks": [
                        {
                            "type": "tool_result",
                            "tool_call_id": "c4",
                            "name": "",
                            "content": repr(data),
                            "success": True,
                        }
                    ],
                },
            ],
            action_results=[
                {
                    "ability_name": "load_skill",
                    "action_result": {"outcome": "success", "data": data},
                }
            ],
        )
        connection.execute("update branches set head_node_id = 'n4' where branch_id = 'b1'")
        connection.commit()
    finally:
        connection.close()

    trajectory = normalize_session(path, "s1")
    ability = next(
        item for item in trajectory.abilities if item.full_name == "cutting-tool.cutter-agent"
    )
    member = next(item for item in ability.members if item.key == "cutting-tool-requirement")
    assert member.type == "skill"
    assert member.loaded_turns == (4,)


def test_trajectory_id_is_deterministic(tmp_path: Path) -> None:
    path = _create_source(tmp_path)
    first = normalize_session(path, "s1")
    second = normalize_session(path, "s1")
    assert first.traj_id == second.traj_id
    assert first.traj_id == trajectory_id("s1", "b1", "2026-11-24T07:00:00+00:00")


def test_write_package_and_refuse_overwrite(tmp_path: Path) -> None:
    path = _create_source(tmp_path)
    output_root = tmp_path / "trajectories"
    trajectory = normalize_session(path, "s1", output_root=output_root)
    target = output_root / trajectory.traj_id
    assert (target / "meta.json").is_file()
    assert (target / "transcript.jsonl").is_file()
    assert (target / "artifacts").is_dir()
    assert (target / "input_snapshot").is_dir()
    meta = json.loads((target / "meta.json").read_text(encoding="utf-8"))
    assert meta["traj_id"] == trajectory.traj_id
    assert meta["segments"][0]["start_turn"] == 1
    assert meta["replayable"] is False
    with pytest.raises(PackageWriteError):
        normalize_session(path, "s1", output_root=output_root)


def test_schema_version_rejected(tmp_path: Path) -> None:
    path = _create_source(tmp_path, context_version=2)
    with pytest.raises(SourceSchemaError):
        inspect_source(path)


def test_missing_session_and_branch(tmp_path: Path) -> None:
    path = _create_source(tmp_path)
    with pytest.raises(SessionNotFoundError):
        normalize_session(path, "missing")
    with pytest.raises(BranchNotFoundError):
        normalize_session(path, "s1", branch_id="missing")
