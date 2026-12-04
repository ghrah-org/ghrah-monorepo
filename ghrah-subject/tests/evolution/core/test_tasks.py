# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""T1/T2 最小流水线：任务快照 → M1 → M1B → M3a → 参与/留出集 → pending 子任务。"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

from ghrah.subject.evolution.core import (
    AbilityBase,
    GoalDecision,
    MemberBase,
    Patch,
    StaticGoalJudge,
    StaticMemberJudge,
    StaticPatchJudge,
    TaskStore,
    aggregate_task,
    create_task,
    run_member_subtask,
    run_member_synthesis,
    run_task,
    run_task_end_to_end,
)
from ghrah.subject.evolution.core.domain.ids import trajectory_id

SESSION_ID = "s1"
BRANCH_ID = "b1"
STARTED_AT = "2026-11-26T00:00:00+00:00"


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _create_source(tmp_path: Path) -> Path:
    path = tmp_path / "action-chains.sqlite3"
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE sessions (
              session_id TEXT PRIMARY KEY, agent_name TEXT NOT NULL, name TEXT,
              root_node_id TEXT, active_branch_id TEXT, lifecycle TEXT,
              system_prompt TEXT, created_at TEXT
            );
            CREATE TABLE branches (
              branch_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, name TEXT,
              head_node_id TEXT, lifecycle TEXT, parent_branch_id TEXT,
              fork_point_node_id TEXT, created_at TEXT
            );
            CREATE TABLE nodes (
              id TEXT PRIMARY KEY, parent_id TEXT, agent_name TEXT NOT NULL,
              session_id TEXT NOT NULL, timestamp TEXT NOT NULL, iteration INTEGER NOT NULL,
              created_on_branch_id TEXT NOT NULL, is_snapshot INTEGER NOT NULL,
              ability_names TEXT NOT NULL, agent_state TEXT NOT NULL,
              messages_delta TEXT NOT NULL, messages_snapshot TEXT,
              action_results TEXT NOT NULL, metadata TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE mm_deliveries (
              seq INTEGER PRIMARY KEY, delivery_id TEXT, message_id TEXT,
              recipient_id TEXT, state TEXT, attempts INTEGER, error TEXT,
              consumed_node_id TEXT, last_node_id TEXT, target_session_id TEXT
            );
            CREATE TABLE ability_tools (
              name TEXT, alias TEXT, member TEXT
            );
            CREATE TABLE ability_grants (alias TEXT, instance TEXT);
            CREATE TABLE ability_instances (id TEXT, digest TEXT);
            CREATE TABLE ability_versions (digest TEXT, definition TEXT);
            CREATE TABLE context_schema (singleton INTEGER PRIMARY KEY, version INTEGER);
            CREATE TABLE ability_tree_schema (version INTEGER);
            """
        )
        connection.execute(
            "insert into sessions (session_id, agent_name, name, root_node_id, "
            "active_branch_id, lifecycle, system_prompt, created_at) values "
            "('s1', 'a1', 'Session 1', 'n0', 'b1', 'open', '系统', ?)",
            (STARTED_AT,),
        )
        connection.execute(
            "insert into branches (branch_id, session_id, name, head_node_id, lifecycle, "
            "created_at) values ('b1', 's1', 'main', 'n1', 'open', ?)",
            (STARTED_AT,),
        )
        snapshot_messages = [
            {"role": "system", "content_blocks": [{"type": "text", "text": "系统"}]}
        ]
        connection.execute(
            "insert into nodes values ('n0', null, 'a1', 's1', ?, 0, 'b1', 1, '[\"init\"]', "
            "'{}', '[]', ?, '[]', '{}', ?)",
            (STARTED_AT, _json(snapshot_messages), STARTED_AT),
        )
        delta = [
            {
                "role": "user",
                "content_blocks": [{"type": "text", "text": "请处理任务"}],
                "metadata": {"message_id": "m1", "delivery_id": "d1"},
            },
            {
                "role": "ai",
                "content_blocks": [
                    {"type": "tool_call", "id": "c1", "name": "demo-skill", "arguments": {}}
                ],
            },
            {
                "role": "tool",
                "content_blocks": [
                    {
                        "type": "tool_result",
                        "tool_call_id": "c1",
                        "name": "",
                        "content": "{'ok': True}",
                        "success": True,
                    }
                ],
            },
            {
                "role": "ai",
                "content_blocks": [{"type": "text", "text": "完成"}],
            },
        ]
        action_results = [
            {
                "ability_name": "demo-skill",
                "action_result": {"outcome": "success", "data": {"ok": True}},
            }
        ]
        connection.execute(
            "insert into nodes values ('n1', 'n0', 'a1', 's1', ?, 1, 'b1', 0, "
            "'[\"demo-skill\"]', '{}', ?, null, ?, ?, ?)",
            (
                "2026-11-26T00:00:01+00:00",
                _json(delta),
                _json(action_results),
                _json({"response_metadata": {"model": "test-model"}}),
                "2026-11-26 00:00:01",
            ),
        )
        connection.execute(
            "insert into mm_deliveries values (1, 'd1', 'm1', 'a1', 'completed', 1, null, "
            "'n1', 'n1', 's1')"
        )
        connection.execute(
            "insert into ability_tools (name, alias, member) values "
            "('demo-skill', 'demo', 'demo-skill')"
        )
        connection.execute(
            "insert into ability_grants (alias, instance) values ('demo', 'demo-pkg')"
        )
        connection.execute(
            "insert into ability_instances (id, digest) values ('demo-pkg', 'sha256:demo')"
        )
        connection.execute(
            "insert into ability_versions (digest, definition) values (?, ?)",
            (
                "sha256:demo",
                _json(
                    {
                        "identity": {"namespace": "demo", "name": "pkg", "version": "1.0.0"},
                        "skills": {"demo-skill": {}},
                    }
                ),
            ),
        )
        connection.execute("insert into context_schema (singleton, version) values (1, 4)")
        connection.execute("insert into ability_tree_schema (version) values (6)")
        connection.commit()
    finally:
        connection.close()
    return path


def _ability(tmp_path: Path) -> AbilityBase:
    package_root = tmp_path / "ability"
    skill_dir = package_root / "skills" / "demo-skill"
    skill_dir.mkdir(parents=True)
    (package_root / "ability.yaml").write_text(
        "format: ghrah.ability-definition\n"
        "schema_version: '2'\n"
        "identity:\n"
        "  namespace: demo\n"
        "  name: pkg\n"
        "  version: 1.0.0\n"
        "title: Demo\n"
        "description: Demo package.\n"
        "members: []\n",
        encoding="utf-8",
        newline="\n",
    )
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: demo-skill\n"
        "description: Demo skill.\n"
        "metadata:\n"
        "  title: Demo\n"
        "---\n\n"
        "# Demo\n\n"
        "- old\n",
        encoding="utf-8",
        newline="\n",
    )
    return AbilityBase(
        full_name="demo.pkg",
        version="1.0.0",
        digest="sha256:base",
        package_root=package_root,
        members=(MemberBase(key="demo-skill", type="skill", sha256="sha256:skill"),),
    )


def test_create_and_run_task_reaches_pending_subtask(tmp_path: Path) -> None:
    source = _create_source(tmp_path)
    ability = _ability(tmp_path)
    out_root = tmp_path / "tasks"
    task = create_task(
        task_id="task-1",
        ability=ability,
        source=source,
        check_report={
            "check_id": "check-1",
            "sha256": "sha256:report",
            "admissible_for_evolution": True,
            "verdict": "admit",
        },
        out_root=out_root,
        created_at="2026-11-26T01:00:00+00:00",
    )
    assert task.status == "created"
    task_dir = out_root / "task-1"
    snapshot = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
    assert snapshot["pool"]["count"] == 1
    assert snapshot["members"][0]["key"] == "demo-skill"

    traj_id = trajectory_id(SESSION_ID, BRANCH_ID, STARTED_AT)
    judge = StaticGoalJudge(
        {
            traj_id: GoalDecision(
                relevant=True,
                main_goal="请处理任务",
                task_type="qa",
                confidence="high",
            )
        }
    )
    result = run_task(
        "task-1",
        out_root=out_root,
        judge=judge,
        now="2026-11-26T02:00:00+00:00",
    )
    assert result["status"] == "running"
    assert (task_dir / "trajectories" / traj_id / "goal.json").is_file()
    assert (task_dir / "ingest" / "relevance.jsonl").is_file()
    assert (task_dir / "ingest" / "excluded.jsonl").is_file()
    assert (task_dir / "ingest" / "outcomes" / f"{traj_id}.json").is_file()
    assert (task_dir / "ingest" / "participation.json").is_file()
    assert (task_dir / "ingest" / "eval_split.json").is_file()
    with TaskStore(task_dir / "evolution.db") as store:
        subtasks = store.list_subtasks("task-1")
        assert len(subtasks) == 1
        assert subtasks[0].member_key == "demo-skill"
        assert subtasks[0].status == "pending"
        assert store.get_task("task-1").status == "running"

    member_result = run_member_subtask(
        "task-1",
        root=out_root,
        member_key="demo-skill",
        judge=StaticMemberJudge(),
        now="2026-11-26T03:00:00+00:00",
    )
    assert member_result["run"]["member_key"] == "demo-skill"
    assert (task_dir / "members" / "demo-skill" / "records.json").is_file()
    synthesis = run_member_synthesis(
        "task-1",
        root=out_root,
        member_key="demo-skill",
        judge=StaticPatchJudge(),
    )
    assert synthesis["patch_changes"] == 0
    assert (task_dir / "members" / "demo-skill" / "patch" / "files" / "SKILL.md").is_file()
    member_outcome = json.loads(
        (task_dir / "members" / "demo-skill" / "outcome.json").read_text(encoding="utf-8")
    )
    assert member_outcome["status"] == "no_patch"


def test_end_to_end_pipeline_reaches_candidate(tmp_path: Path) -> None:
    source = _create_source(tmp_path)
    ability = _ability(tmp_path)
    out_root = tmp_path / "tasks"
    create_task(
        task_id="task-e2e",
        ability=ability,
        source=source,
        check_report={
            "check_id": "check-1",
            "sha256": "sha256:report",
            "admissible_for_evolution": True,
            "verdict": "admit",
        },
        out_root=out_root,
        created_at="2026-11-26T01:00:00+00:00",
    )
    traj_id = trajectory_id(SESSION_ID, BRANCH_ID, STARTED_AT)
    goal_judge = StaticGoalJudge(
        {
            traj_id: GoalDecision(
                relevant=True,
                main_goal="请处理任务",
                task_type="qa",
                confidence="high",
            )
        }
    )
    member_judge = StaticMemberJudge()

    class _PatchJudge:
        def propose(self, member_key, member_text, records):
            return (Patch(file="SKILL.md", op="replace", before="- old", after="- new"),)

    result = run_task_end_to_end(
        "task-e2e",
        root=out_root,
        goal_judge=goal_judge,
        member_judge=member_judge,
        patch_judge=_PatchJudge(),
        now="2026-11-26T02:00:00+00:00",
    )
    assert result["decision"] == "manual_review"
    assert result["status"] == "done"
    task_dir = out_root / "task-e2e"
    assert (task_dir / "candidate" / "ability.yaml").is_file()
    assert (task_dir / "delta.yaml").is_file()
    assert (task_dir / "evaluation.yaml").is_file()
    assert (task_dir / "report.json").is_file()
    report = json.loads((task_dir / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "done"
    assert report["decision"] == "manual_review"
    assert report["verification"]["ok"] is True
    assert report["changes"]


def test_zero_patch_member_is_not_aggregated(tmp_path: Path) -> None:
    source = _create_source(tmp_path)
    ability = _ability(tmp_path)
    out_root = tmp_path / "tasks"
    create_task(
        task_id="task-zero",
        ability=ability,
        source=source,
        check_report={
            "check_id": "check-1",
            "sha256": "sha256:report",
            "admissible_for_evolution": True,
            "verdict": "admit",
        },
        out_root=out_root,
        created_at="2026-11-26T01:00:00+00:00",
    )
    traj_id = trajectory_id(SESSION_ID, BRANCH_ID, STARTED_AT)
    run_task(
        "task-zero",
        out_root=out_root,
        judge=StaticGoalJudge(
            {
                traj_id: GoalDecision(
                    relevant=True,
                    main_goal="请处理任务",
                    task_type="qa",
                    confidence="high",
                )
            }
        ),
    )
    run_member_subtask(
        "task-zero",
        root=out_root,
        member_key="demo-skill",
        judge=StaticMemberJudge(),
    )
    run_member_synthesis(
        "task-zero",
        root=out_root,
        member_key="demo-skill",
        judge=StaticPatchJudge(),
    )
    result = aggregate_task("task-zero", root=out_root)
    assert result["status"] == "no_patch"
    assert not (out_root / "task-zero" / "candidate").exists()
    with TaskStore(out_root / "task-zero" / "evolution.db") as store:
        assert store.get_task("task-zero").status == "rejected"


def test_end_to_end_auto_adopts_verified_candidate(tmp_path: Path) -> None:
    source = _create_source(tmp_path)
    ability = _ability(tmp_path)
    out_root = tmp_path / "tasks"
    install_root = tmp_path / "installed"
    create_task(
        task_id="task-auto",
        ability=ability,
        source=source,
        check_report={
            "check_id": "check-1",
            "sha256": "sha256:report",
            "admissible_for_evolution": True,
            "verdict": "admit",
        },
        out_root=out_root,
        created_at="2026-11-26T01:00:00+00:00",
    )
    traj_id = trajectory_id(SESSION_ID, BRANCH_ID, STARTED_AT)
    goal_judge = StaticGoalJudge(
        {
            traj_id: GoalDecision(
                relevant=True,
                main_goal="请处理任务",
                task_type="qa",
                confidence="high",
            )
        }
    )

    class _PatchJudge:
        def propose(self, member_key, member_text, records):
            return (Patch(file="SKILL.md", op="replace", before="- old", after="- new"),)

    result = run_task_end_to_end(
        "task-auto",
        root=out_root,
        goal_judge=goal_judge,
        member_judge=StaticMemberJudge(),
        patch_judge=_PatchJudge(),
        install_root=install_root,
        auto_adopt=True,
        now="2026-11-26T02:00:00+00:00",
    )
    assert result["decision"] == "adopt"
    assert result["status"] == "done"
    task_dir = out_root / "task-auto"
    adoption = json.loads((task_dir / "adoption.json").read_text(encoding="utf-8"))
    assert adoption["version"] == "1.0.1"
    assert Path(adoption["root"]).is_dir()
    report = json.loads((task_dir / "report.json").read_text(encoding="utf-8"))
    assert report["version"]["adopted"] is True
    assert report["version"]["installed_version"] == "1.0.1"


def test_create_and_run_task_across_projects(tmp_path: Path) -> None:
    source_one = _create_source(tmp_path)
    source_two = tmp_path / "two" / "action-chains.sqlite3"
    source_two.parent.mkdir(parents=True)
    shutil.copy2(source_one, source_two)
    connection = sqlite3.connect(source_two)
    try:
        connection.execute("update sessions set session_id = 's2', active_branch_id = 'b2'")
        connection.execute("update branches set branch_id = 'b2', session_id = 's2'")
        connection.execute("update nodes set session_id = 's2', created_on_branch_id = 'b2'")
        connection.commit()
    finally:
        connection.close()

    ability = _ability(tmp_path)
    out_root = tmp_path / "tasks"
    create_task(
        task_id="multi-task",
        ability=ability,
        check_report={
            "check_id": "check-1",
            "sha256": "sha256:report",
            "admissible_for_evolution": True,
            "verdict": "admit",
        },
        out_root=out_root,
        created_at="2026-11-26T01:00:00+00:00",
        selections=[
            {"project_id": "p1", "session_id": "s1", "source_db": str(source_one)},
            {"project_id": "p2", "session_id": "s2", "source_db": str(source_two)},
        ],
    )
    task_dir = out_root / "multi-task"
    snapshot = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
    assert snapshot["pool"]["count"] == 2
    assert {item["project_id"] for item in snapshot["sources"]} == {"p1", "p2"}
    assert {ref["project_id"] for ref in snapshot["pool"]["refs"]} == {"p1", "p2"}

    traj_one = trajectory_id("s1", "b1", STARTED_AT)
    traj_two = trajectory_id("s2", "b2", STARTED_AT)
    judge = StaticGoalJudge(
        {
            traj_one: GoalDecision(
                relevant=True,
                main_goal="test",
                task_type="qa",
                confidence="high",
            ),
            traj_two: GoalDecision(
                relevant=True,
                main_goal="test",
                task_type="qa",
                confidence="high",
            ),
        }
    )
    result = run_task(
        "multi-task",
        out_root=out_root,
        judge=judge,
        now="2026-11-26T02:00:00+00:00",
    )
    assert result["status"] == "running"
    assert (task_dir / "trajectories" / traj_one / "goal.json").is_file()
    assert (task_dir / "trajectories" / traj_two / "goal.json").is_file()
    member_summary = result["participation"]["members"][0]
    assert member_summary["participating_trajectories"] == 2

    member = run_member_subtask(
        "multi-task",
        root=out_root,
        member_key="demo-skill",
        judge=StaticMemberJudge(),
        now="2026-11-26T03:00:00+00:00",
    )
    assert member["run"]["member_key"] == "demo-skill"
    assert (task_dir / "members" / "demo-skill" / "records.json").is_file()
