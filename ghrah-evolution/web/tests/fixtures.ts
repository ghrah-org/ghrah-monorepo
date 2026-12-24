// 单测夹具：形状对照 ghrah-evolution 真实 view 响应，覆盖任务详情所有分支。
export function sampleView() {
  return {
    schema_version: "evolution.view.v1",
    task: {
      task_id: "evo-20261224-001",
      status: "done",
      created_at: "2026-12-24T10:00:00+08:00",
      started_at: "2026-12-24T10:00:01+08:00",
      finished_at: "2026-12-24T10:03:20+08:00",
      duration_ms: 199000,
      running_since: null,
      result_version: "1.1.0",
      error_code: null,
      error_detail: null,
      revision: 9,
    },
    context: {
      ability: { full_name: "ghrah/ability/deploy-guard", version: "1.0.0" },
      pool: { count: 12, sha256: "pool-sha256-0123456789abcdef0123456789abcdef" },
    },
    context_meta: {
      schema_version: 1,
      revision: 2,
      sha256: "ctx-sha",
      bytes: 2048,
      created_at: "2026-12-24T10:00:00+08:00",
      updated_at: "2026-12-24T10:03:20+08:00",
    },
    members: [],
    subtasks: [],
    stages: {
      ingest: {
        stage: "ingest",
        status: "done",
        revision: 1,
        schema_version: 1,
        payload_sha256: "ingest-sha",
        created_at: "2026-12-24T10:00:02+08:00",
        updated_at: "2026-12-24T10:00:05+08:00",
        payload_bytes: 5120,
        payload: {
          goal_report: {
            total: 12,
            included_count: 8,
            records: [
              {
                traj_id: "traj-001",
                filter_status: "pass",
                decision: { task_type: "bugfix", main_goal: "修复部署超时" },
              },
              {
                traj_id: "traj-002",
                filter_status: "fail",
                decision: { task_type: "feature", main_goal: "新增回滚脚本" },
              },
            ],
          },
          labels: {
            "traj-001": { status: "pass" },
            "traj-002": { status: "fail" },
            "traj-003": { status: "unknown" },
          },
          participation: {
            summary: { participating: 2, evolvable: 1 },
            members: [
              {
                key: "skill:deploy-guard",
                type: "skill",
                evidence: { called: 3, loaded: 2 },
                confidence: "high",
                evolvable: true,
                status: "evolved",
              },
              {
                key: "tool:git",
                type: "tool",
                evidence: { called: 5, loaded: 1 },
                confidence: "medium",
                evolvable: false,
                status: "skipped",
              },
            ],
          },
        },
      },
      analysis: {
        stage: "analysis",
        status: "done",
        revision: 2,
        schema_version: 1,
        payload_sha256: "analysis-sha",
        created_at: "2026-12-24T10:00:06+08:00",
        updated_at: "2026-12-24T10:00:20+08:00",
        payload_bytes: 8192,
        payload: {
          summary: { records: 3, rejected: 1 },
          members: [
            {
              member_key: "alice",
              status: "succeeded",
              rejected: 1,
              records: [
                {
                  record_id: "rec-1",
                  label: { status: "pass" },
                  role: "primary",
                  failure_causes: [
                    { title: "根因", content: "超时配置缺失", evidence_turns: [3, 7] },
                  ],
                  failure_memory: "旧失败记忆",
                  success_memory: "成功经验文本",
                  novel_knowledge: [{ title: "新知", content: "重试应带退避", evidence_turns: [2] }],
                },
                {
                  record_id: "rec-2",
                  label: { status: "fail" },
                  role: "secondary",
                  failure_causes: [],
                  failure_memory: [{ title: "失败记忆", content: "", evidence_turns: [] }],
                  success_memory: [],
                  lean_path: null,
                  novel_knowledge: [],
                },
              ],
            },
            {
              member_key: "bob",
              status: "running",
              rejected: 0,
              records: [
                {
                  record_id: "rec-3",
                  label: { status: "unknown" },
                  role: "observer",
                  failure_causes: [],
                  failure_memory: "记忆",
                  success_memory: "路径",
                  novel_knowledge: null,
                },
              ],
            },
          ],
        },
      },
      synthesis: {
        stage: "synthesis",
        status: "running",
        revision: 3,
        schema_version: 1,
        payload_sha256: "synthesis-sha",
        created_at: "2026-12-24T10:00:21+08:00",
        updated_at: "2026-12-24T10:01:00+08:00",
        payload_bytes: 4096,
        payload: {
          summary: { clusters: 2, patches: 2 },
          members: [
            {
              member_key: "alice",
              patch_changes: 3,
              clusters: [
                {
                  cluster_id: "c1",
                  title: "超时处理",
                  count: 2,
                  mechanism: "增加超时重试",
                  record_ids: ["rec-1"],
                  basis: "shared",
                },
                {
                  cluster_id: "c2",
                  title: "",
                  count: 1,
                  mechanism: "",
                  record_ids: [],
                  basis: "single",
                },
              ],
              applied: [
                { file: "skills/deploy-guard/SKILL.md", op: "update", rationale: "补充排障步骤" },
                { file: "tools/retry.ts", op: "add", rationale: "增加重试" },
              ],
              rejected: [{ patch: { file: "legacy/old.ts", op: "delete" }, reason: "依赖未确认" }],
              changed_files: {
                "skills/deploy-guard/SKILL.md": { hash: "a" },
                "tools/retry.ts": { hash: "b" },
              },
              removed_files: ["legacy/old.ts"],
            },
            {
              member_key: "bob",
              patch_changes: 1,
              clusters: [
                {
                  cluster_id: "c3",
                  title: "观察项",
                  count: 1,
                  mechanism: "记录",
                  record_ids: ["rec-3"],
                  basis: "single",
                },
              ],
              applied: [],
              rejected: [],
              changed_files: {},
              removed_files: [],
            },
          ],
        },
      },
      aggregate: {
        stage: "aggregate",
        status: "done",
        revision: 4,
        schema_version: 1,
        payload_sha256: "aggregate-sha",
        created_at: "2026-12-24T10:01:01+08:00",
        updated_at: "2026-12-24T10:01:20+08:00",
        payload_bytes: 2048,
        payload: {
          status: "ready",
          ability: {
            full_name: "ghrah/ability/deploy-guard",
            base_version: "1.0.0",
            new_version: "1.1.0",
            package_digest: "sha256:0123456789abcdef0123456789abcdef",
          },
          members: [
            {
              member_key: "alice",
              files_added: ["tools/retry.ts"],
              files_changed: ["skills/deploy-guard/SKILL.md"],
              files_removed: ["legacy/old.ts"],
              patch_changes: 3,
            },
            {
              member_key: "bob",
              files_added: [],
              files_changed: [],
              files_removed: [],
              patch_changes: 1,
            },
          ],
          warnings: ["warn-one"],
        },
      },
      evaluation: {
        stage: "evaluation",
        status: "done",
        revision: 5,
        schema_version: 1,
        payload_sha256: "evaluation-sha",
        created_at: "2026-12-24T10:01:21+08:00",
        updated_at: "2026-12-24T10:03:20+08:00",
        payload_bytes: 3072,
        payload: {
          candidate: "1.1.0",
          baseline: "1.0.0",
          decision: "manual_review",
          summary: { budget_stopped: false },
          cases: [{ case_id: "case-1", ok: true }],
          eval_set: {
            set_id: "eval-2026",
            positives: 12,
            not_replayable: false,
            label_snapshot_sha256: "abcdef0123456789abcdef0123456789",
          },
          verification: {
            ok: false,
            digest: "verify-digest-1234567890",
            checks: [
              { id: "manifest", ok: true, detail: "ok detail" },
              { id: "schema", ok: false, detail: "bad schema" },
            ],
          },
          model_alignment: {
            aligned: false,
            used_model: "glm-5.3",
            mismatch_cases: [{ case_id: "x" }],
          },
          adoption: null,
        },
      },
    },
    stage_order: ["ingest", "analysis", "synthesis", "aggregate", "evaluation"],
    report: {
      status: "done",
      mode: "full",
      decision: "manual_review",
      summary: {
        trajectories: 12,
        included: 8,
        records: 3,
        changes: 2,
        verification_ok: false,
      },
      problems: [
        { member_key: "alice", kind: "knowledge_gap", title: "知识缺口", confidence: "high" },
        { title: "缺少成员键的问题" },
      ],
      changes: [
        { member_key: "alice", files: 2, proposed: 2, applied: 2, rejected: 1 },
        { member_key: "bob", files: 0, proposed: 0, applied: 0, rejected: 0 },
      ],
      verification: { ok: false, checks: [] },
      version: {
        base_version: "1.0.0",
        candidate_version: "1.1.0",
        installed_version: "1.0.0",
      },
      notices: ["notice one", "notice two"],
    },
    storage: {
      measure: "bytes",
      rows: { task_state: 1, context_meta: 1, stage_ingest: 2 },
      bytes: {
        context: 2048,
        stages: { ingest: 5120, analysis: 8192, synthesis: 4096, aggregate: 2048, evaluation: 3072 },
        stage_total: 22528,
        context_plus_stages: 24576,
      },
    },
    capabilities: {
      refresh: true,
      start: false,
      retry: true,
      cancel: true,
      adopt: true,
      rollback: true,
    },
    etag: "etag-9",
  };
}

export function sampleSummary(overrides: Record<string, unknown> = {}) {
  return {
    task_id: "evo-20261224-001",
    status: "done",
    created_at: "2026-12-24T10:00:00+08:00",
    started_at: "2026-12-24T10:00:01+08:00",
    finished_at: "2026-12-24T10:03:20+08:00",
    duration_ms: 199000,
    result_version: "1.1.0",
    error_code: null,
    ability: { full_name: "ghrah/ability/deploy-guard", version: "1.0.0" },
    subtask_count: 2,
    stage_count: 5,
    decision: "manual_review",
    payload_bytes: 24576,
    ...overrides,
  };
}

export function sampleCatalog() {
  return {
    trajectories: [
      {
        session_id: "sess-001",
        project_id: "proj-alpha-11111111",
        project_name: "客户",
        branch_id: "main",
        title: "部署超时排查",
        node_count: 12,
        updated_at: "2026-12-24T09:50:00+08:00",
        ability_names: ["deploy-guard", "retry"],
      },
      {
        session_id: "sess-002",
        project_id: "proj-alpha-11111111",
        project_name: "客户",
        branch_id: "feat",
        title: "回滚脚本设计",
        node_count: 5,
        updated_at: "2026-12-24T09:40:00+08:00",
        ability_names: ["deploy-guard"],
      },
      {
        session_id: "sess-003",
        project_id: "proj-beta-22222222",
        project_name: "客户",
        branch_id: "main",
        title: "发布清单整理",
        node_count: 3,
        updated_at: "2026-12-24T09:30:00+08:00",
        ability_names: [],
      },
    ],
    abilities: [
      { full_name: "ghrah/ability/deploy-guard", version: "1.0.0", title: "部署守护", member_count: 2, skill_count: 3 },
      { full_name: "ghrah/ability/rollback", version: "0.2.0", title: "回滚", member_count: 1, skill_count: 1 },
    ],
    models: [
      { name: "glm-5.3", model_name: "glm-5.3-air", api_format: "openai" },
      { name: "backup", model_name: "backup-model" },
    ],
  };
}
