// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 进化工作台的线上数据形状。字段与原始
 * `components/evolution/types.ts`、`pages/evolution.vue` 保持一致；
 * 阶段 payload 由后端按阶段写入，这里用可选字段描述界面真正读取的部分，
 * 并保留下标签名，避免对后端新增字段做无根据的窄化。
 */

export type EvolutionStageName = "ingest" | "analysis" | "synthesis" | "aggregate" | "evaluation";

export type EvolutionStatus =
  | "created"
  | "queued"
  | "ingesting"
  | "analyzing"
  | "running"
  | "aggregating"
  | "evaluating"
  | "rejected"
  | "failed"
  | "done";

export type TaskFilter = "all" | "running" | "rejected" | "done";
export type RunMode = "full" | "ingest";
export type ToastKind = "" | "ok" | "err";

export interface AbilityInfo {
  full_name?: string;
  version?: string;
  digest?: string;
  base_version?: string;
  new_version?: string;
  package_digest?: string;
  [key: string]: unknown;
}

export interface PoolInfo {
  count?: number;
  sha256?: string;
  [key: string]: unknown;
}

export interface GoalReport {
  total?: number;
  included?: number;
  included_count?: number;
  excluded?: number;
  needs_review?: number;
  excluded_ratio?: number;
  status?: string;
  error_code?: string | null;
  records?: GoalRecord[];
  [key: string]: unknown;
}

export interface GoalRecord {
  traj_id: string;
  filter_status?: string;
  relevant?: boolean;
  task_type?: string;
  main_goal?: string;
  decision?: {
    task_type?: string;
    main_goal?: string;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

export interface ParticipationMember {
  key: string;
  type: string;
  participating_trajectories?: number;
  evidence?: { loaded?: number; called?: number; failed?: number; [key: string]: unknown };
  confidence?: string;
  evolvable?: boolean;
  status: string;
  [key: string]: unknown;
}

export interface Participation {
  summary?: { participating?: number; evolvable?: number; skipped?: number; [key: string]: unknown };
  members?: ParticipationMember[];
  [key: string]: unknown;
}

export interface LabelInfo {
  status?: string;
  [key: string]: unknown;
}

export interface IngestPayload {
  goal_report?: GoalReport;
  labels?: Record<string, LabelInfo>;
  participation?: Participation | null;
  [key: string]: unknown;
}

export interface AnalysisRecord {
  record_id: string;
  label?: { status?: string; [key: string]: unknown };
  role?: string;
  failure_causes?: unknown;
  failure_memory?: unknown;
  success_memory?: unknown;
  lean_path?: unknown;
  novel_knowledge?: unknown;
  [key: string]: unknown;
}

export interface AnalysisMember {
  member_key: string;
  status?: string;
  rejected?: number;
  records?: AnalysisRecord[];
  [key: string]: unknown;
}

export interface AnalysisPayload {
  summary?: { records?: number; rejected?: number; [key: string]: unknown };
  members?: AnalysisMember[];
  [key: string]: unknown;
}

export interface SynthesisCluster {
  cluster_id: string;
  title?: string;
  count?: number;
  mechanism?: string;
  record_ids?: unknown[];
  basis?: string;
  [key: string]: unknown;
}

export interface AppliedPatch {
  file: string;
  op: string;
  rationale?: string;
  [key: string]: unknown;
}

export interface RejectedPatch {
  patch?: { file?: string; op?: string; [key: string]: unknown };
  reason?: string;
  [key: string]: unknown;
}

export interface SynthesisMember {
  member_key: string;
  clusters?: SynthesisCluster[];
  applied?: AppliedPatch[];
  rejected?: RejectedPatch[];
  patch_changes?: number;
  changed_files?: Record<string, unknown>;
  removed_files?: string[];
  [key: string]: unknown;
}

export interface SynthesisPayload {
  summary?: { clusters?: number; patches?: number; [key: string]: unknown };
  members?: SynthesisMember[];
  [key: string]: unknown;
}

export interface AggregateMember {
  member_key: string;
  files_added?: unknown[];
  files_changed?: unknown[];
  files_removed?: unknown[];
  patch_changes?: number;
  [key: string]: unknown;
}

export interface AggregatePayload {
  status?: string;
  ability?: AbilityInfo;
  members?: AggregateMember[];
  warnings?: string[];
  [key: string]: unknown;
}

export interface VerificationCheck {
  id: string;
  ok: boolean;
  detail?: string;
  [key: string]: unknown;
}

export interface VerificationInfo {
  ok?: boolean;
  checks?: VerificationCheck[];
  violations?: string[];
  digest?: string;
  [key: string]: unknown;
}

export interface EvaluationSet {
  set_id?: string;
  positives?: number;
  not_replayable?: boolean;
  label_snapshot_sha256?: string;
  [key: string]: unknown;
}

export interface ModelAlignment {
  aligned?: boolean;
  used_model?: string;
  mismatch_cases?: unknown[];
  [key: string]: unknown;
}

export interface AdoptionInfo {
  version?: string;
  full_name?: string;
  [key: string]: unknown;
}

export interface EvaluationPayload {
  candidate?: string;
  baseline?: string;
  decision?: string | null;
  summary?: { budget_stopped?: boolean; [key: string]: unknown };
  cases?: unknown[];
  eval_set?: EvaluationSet;
  verification?: VerificationInfo;
  model_alignment?: ModelAlignment;
  adoption?: AdoptionInfo | null;
  [key: string]: unknown;
}

export interface EvolutionStagePayloads {
  ingest: IngestPayload;
  analysis: AnalysisPayload;
  synthesis: SynthesisPayload;
  aggregate: AggregatePayload;
  evaluation: EvaluationPayload;
}

export interface EvolutionStageState<N extends EvolutionStageName = EvolutionStageName> {
  stage: N;
  status: string;
  revision: number;
  schema_version: number;
  payload_sha256: string;
  created_at: string;
  updated_at: string;
  payload_bytes: number;
  payload: EvolutionStagePayloads[N];
}

export type EvolutionStages = { [N in EvolutionStageName]?: EvolutionStageState<N> };

export interface TaskReportProblem {
  member_key?: string;
  kind?: string;
  title?: string;
  confidence?: string;
  [key: string]: unknown;
}

export interface TaskReportChange {
  member_key?: string;
  files?: number;
  proposed?: number;
  applied?: number;
  rejected?: number;
  [key: string]: unknown;
}

export interface TaskReport {
  status?: string;
  mode?: string;
  decision?: string;
  summary?: {
    trajectories?: number;
    included?: number;
    excluded?: number;
    needs_review?: number;
    participating?: number;
    evolvable?: number;
    records?: number;
    changes?: number;
    verification_ok?: boolean;
    [key: string]: unknown;
  };
  problems?: TaskReportProblem[];
  changes?: TaskReportChange[];
  verification?: VerificationInfo;
  version?: {
    base_version?: string;
    candidate_version?: string;
    candidate_digest?: string;
    adopted?: boolean;
    installed_version?: string;
    installed_root?: string;
    [key: string]: unknown;
  };
  notices?: string[];
  [key: string]: unknown;
}

export interface EvolutionContext {
  ability?: AbilityInfo;
  pool?: PoolInfo;
  [key: string]: unknown;
}

export interface EvolutionTaskView {
  schema_version: string;
  task: {
    task_id: string;
    status: string;
    created_at: string;
    started_at: string | null;
    finished_at: string | null;
    duration_ms: number | null;
    running_since?: string | null;
    result_version: string | null;
    error_code: string | null;
    error_detail: string | null;
    revision: number;
    [key: string]: unknown;
  };
  context: EvolutionContext;
  context_meta: {
    schema_version: number;
    revision: number;
    sha256: string;
    bytes: number;
    created_at: string;
    updated_at: string;
    [key: string]: unknown;
  };
  members: Array<Record<string, unknown>>;
  subtasks: Array<Record<string, unknown>>;
  stages: EvolutionStages;
  stage_order: EvolutionStageName[];
  report: TaskReport | null;
  storage: {
    measure: string;
    rows: Record<string, number>;
    bytes: {
      context: number;
      stages: Record<string, number>;
      stage_total: number;
      context_plus_stages: number;
    };
  };
  capabilities: Record<string, boolean>;
  etag: string;
  [key: string]: unknown;
}

/** 任务列表项与原始 evolution.vue 的 EvolutionTaskSummary 完全一致。 */
export interface EvolutionTaskSummary {
  task_id: string;
  status: EvolutionStatus;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  result_version: string | null;
  error_code: string | null;
  ability: { full_name?: string | null; version?: string | null };
  subtask_count: number;
  stage_count: number;
  decision: string | null;
  payload_bytes: number;
}

export interface EvolutionTaskList {
  items: EvolutionTaskSummary[];
  next_cursor: string | null;
}

/** 列表内任务在原始页里只保留摘要字段，视图加载后会就地补齐。 */
export interface EvolutionTask {
  task_id: string;
  status: EvolutionStatus;
  error_code?: string | null;
  ability?: AbilityInfo;
  created_at?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  result_version?: string | null;
  decision?: string | null;
  live?: boolean;
}

/** 创建任务只读取返回的 task_id，其余字段保留给调用方诊断。 */
export interface RawEvolutionTask extends Record<string, unknown> {
  task_id: string;
}

export interface TrajectoryItem {
  session_id: string;
  project_id: string;
  project_name: string;
  branch_id: string;
  title: string;
  node_count: number;
  updated_at: string;
  ability_names: string[];
}

/** 创建任务时随请求下发的 ability 版本描述，来自 Core 能力目录的版本行。 */
export type AbilitySelection = {
  full_name: string;
  version: string;
  package_root: string;
  package_digest: string;
  files: Record<string, string>;
};

export interface AbilityCatalogItem extends AbilitySelection {
  title?: string;
  member_count?: number;
  skill_count?: number;
}

export interface CoreAbilityVersion {
  version: string;
  origin?: string;
  is_latest?: boolean;
  member_count?: number;
  operations?: string[];
  skills?: string[];
  package_root?: string | null;
  package_digest?: string | null;
  files?: Record<string, string> | null;
}

export interface CoreAbilityGroup {
  full_name: string;
  title?: string | null;
  versions?: CoreAbilityVersion[];
  latest_version?: string | null;
  operations?: string[];
  skills?: string[];
}

export interface ModelEndpoint {
  name: string;
  model_name: string;
  api_format?: string;
}

export interface ActionReply {
  job?: string;
  status?: string;
}

export interface TrajectoryGroup {
  projectId: string;
  name: string;
  label: string;
  items: TrajectoryItem[];
}

export interface CreateTaskInput {
  selections: Array<{ project_id: string; session_id: string }>;
  ability: AbilitySelection | null;
  model_endpoint: string | null;
  task_id: string | null;
  mode: RunMode;
}

export interface Toast {
  id: number;
  message: string;
  kind: ToastKind;
}

export interface Catalog {
  trajectories: TrajectoryItem[];
  abilities: AbilityCatalogItem[];
  models: ModelEndpoint[];
}
