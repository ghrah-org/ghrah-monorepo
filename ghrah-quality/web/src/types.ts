// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** 与原 `packages/protocol/src/quality-control.generated.ts` 对齐的严格类型。 */

export type QualityCheckState =
  | "pending"
  | "queued"
  | "running"
  | "done"
  | "failed"
  | "cancelled"
  | "interrupted"
  | "stale"
  | "invalid";

export type QualityVerdict = "pass" | "pass_with_warn" | "reject";
export type QualityItemSeverity = "high" | "warn" | "info";
export type QualityItemStatus = "pass" | "fail" | "skip";
export type QualityGroupStatus = "implemented" | "reserved";

export type QualityProgressView = {
  items_total: number;
  items_done: number;
  current: string;
};

export type QualityEngineProgressView = {
  turns: number;
  tool_calls: number;
  input_tokens: number;
  output_tokens: number;
  model: string;
};

export type QualityErrorInfoView = { code: string; detail: string };

export type QualityCheckStatusView = {
  check_id: string;
  state: QualityCheckState;
  progress: QualityProgressView;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  owner_pid: number | null;
  attempts: number;
  engine: QualityEngineProgressView;
  error: QualityErrorInfoView | null;
};

export type QualityStaticItemView = {
  id: string;
  name: string;
  severity: QualityItemSeverity;
  status: QualityItemStatus;
  detail: string;
  location: string;
  evidence: string[];
  criterion: string;
  suggestion: string;
};

export type QualityGroupCountsView = { pass: number; warn: number; fail: number };
export type QualityReservedItemView = { id: string; reason: string };

export type QualitySkillGroupView = {
  counts: QualityGroupCountsView;
  items: QualityStaticItemView[];
  reserved: QualityReservedItemView[];
};

export type QualityOperationGroupView = {
  status: QualityGroupStatus;
  items: QualityStaticItemView[];
};

export type QualityStaticReportView = {
  skill: QualitySkillGroupView;
  operation: QualityOperationGroupView;
};

export type QualityEngineInfoView = {
  kind: string;
  model: string;
  prompt_version: string;
  turns: number;
  tool_calls: number;
  input_tokens: number;
  output_tokens: number;
  duration_ms: number;
};

export type QualityCoverageView = { skill: QualityGroupStatus; operation: QualityGroupStatus };

export type QualityCheckReportView = {
  check_id: string;
  ability: string;
  ability_version: string;
  target_skill: string;
  sha256: string;
  skill_sha256: string;
  coverage: QualityCoverageView;
  engine: QualityEngineInfoView;
  reproducible: boolean;
  static: QualityStaticReportView;
  unresolved: string[];
  verdict: QualityVerdict;
  admissible_for_evolution: boolean;
  rules_version: string;
};

export type QualityCheckSummaryView = {
  check_id: string;
  state: QualityCheckState;
  package: string;
  ability: string;
  target_skill: string;
  project_id: string | null;
  verdict: QualityVerdict | null;
  created_at: string;
  finished_at: string | null;
  error: string;
  attempts: number;
};

export type QualityTask = QualityCheckSummaryView;

/** 创建任务的请求体；`project_id` 由 API 层追加。 */
export type CreateQualityTaskInput = {
  ability: string;
  ability_version: string;
  skill: string;
  model_endpoint: string | null;
  max_turns: number | null;
  max_tool_calls: number | null;
  auto_start: boolean;
};

/** `POST /api/v1/quality/tasks` 的完整请求体。 */
export type CreateQualityTaskBody = CreateQualityTaskInput & { project_id: string | null };

/** 原始 `/api/v1/agentconf/endpoints` 条目（只取使用到的字段）。 */
export type RawEndpoint = {
  id?: string;
  name?: string;
  model_name?: string;
  provider_name?: string;
  api_format?: string;
};

/** 原始 `/api/v1/ability-package-groups` 条目（只取使用到的字段）。 */
export type RawGroupVersion = {
  version?: string;
  is_latest?: boolean;
  origin?: string;
  skills?: string[];
};

export type RawGroup = {
  namespace?: string;
  name?: string | null;
  full_name?: string;
  title?: string;
  origin?: string;
  latest_version?: string | null;
  skills?: string[];
  versions?: RawGroupVersion[];
};

/** 模型端点下拉项，字段与 origin composable 一致。 */
export type QualityEndpointOption = {
  id: string;
  name: string;
  modelName: string;
  providerName: string;
  apiFormat: string;
};

/** 能力包/目标 Skill 选择项，`ability` 用于展示，`identity` 提交给后端。 */
export type QualitySkillOption = {
  ability: string;
  identity: string;
  version: string;
  title: string;
  skill: string;
  origin: string;
};

export type QualityFilter = "all" | "pending" | "active" | "done" | "abnormal";
export type QualityStateFilter = Exclude<QualityFilter, "all">;
export type QualityBusyAction = "" | "start" | "retry";

/** 选择器加载结果：两个目录互相独立，任一失败都不阻断手工输入或真实任务提交。 */
export type SelectorCatalog = {
  endpoints: QualityEndpointOption[];
  skills: QualitySkillOption[];
  endpointsError: string | null;
  skillsError: string | null;
};

/** 独立部署配置：由宿主页面通过 `window.__GHRAH_QUALITY_CONFIG__` 或组件 prop 提供。 */
export type QualityRuntimeConfig = {
  /** 独立部署时质量后端的 origin/base；留空则走同源相对路径。 */
  apiBaseUrl?: string;
  /** 可选 Bearer token；嵌入环境由宿主/反代处理。 */
  apiToken?: string;
  /** 静态选择器目录；未提供时仍先请求原路径，失败后允许手填。 */
  endpoints?: RawEndpoint[];
  skills?: RawGroupsPayload | RawGroup[];
  /** 独立部署可用 `?quality-catalog=<url>` 指向一个 JSON `{endpoints,skills}` 目录。 */
  catalogUrl?: string;
  locale?: "zh-CN" | "en-US";
};

export type RawGroupsPayload = { groups?: RawGroup[] };
export type RawEndpointsPayload = { endpoints?: RawEndpoint[] };
export type RawTasksPayload = { items?: QualityCheckSummaryView[] };
export type RawConfigPayload = { root?: string };

export type QualityTranslator = (key: string, params?: Record<string, string | number>) => string;
