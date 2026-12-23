/** 质检线格式的最小读取契约；未知枚举保留原值，由展示层显示为中性未知状态。 */
export interface QualityPolicy {
  readonly id: string;
  readonly version: number;
  readonly policy_digest: string;
  readonly rules_digest: string;
  readonly scope: string;
  readonly warnings_block_pass: boolean;
  readonly advisor: Readonly<Record<string, unknown>> & { readonly mode: string };
  readonly limits: Readonly<Record<string, number>>;
  readonly report_ttl_seconds: number;
}

export interface QualitySubject {
  readonly kind: string;
  readonly id: string;
  readonly digest: string;
}

export interface InspectionSummary {
  readonly id: string;
  readonly subject: QualitySubject;
  readonly policy: { readonly id: string };
  readonly status: string;
  readonly verdict: string | null;
  readonly validity: string | null;
  readonly created_at: string;
  readonly updated_at: string;
  readonly advisor: { readonly status: string };
}

export interface InspectionPage {
  readonly items: readonly InspectionSummary[];
  readonly next_cursor: string | null;
}

export type AdvisorStatus =
  | "not_required" | "not_run_due_to_reject" | "running" | "succeeded" | "failed" | "cancelled";

export interface QualityFinding {
  readonly id: string;
  readonly source: string;
  readonly code: string;
  readonly severity: string;
  readonly member: string;
  readonly explanation: string;
  readonly line?: number;
  readonly excerpt?: string;
  readonly suggestion?: string;
  readonly verbatim?: boolean;
}

export interface QualityReport {
  readonly schema: string;
  readonly report_id: string;
  readonly inspection_id: string;
  readonly subject: QualitySubject;
  readonly policy: { readonly id: string; readonly version: number; readonly policy_digest: string; readonly rules_digest: string };
  readonly verdict: string;
  readonly reasons: readonly string[];
  readonly summary: string;
  readonly coverage: {
    readonly declared_scope: string;
    readonly complete_for_scope: boolean;
    readonly evaluated_members: readonly string[];
    readonly not_evaluated_members: readonly (Readonly<Record<string, unknown>> & { readonly member?: string; readonly reason?: string })[];
    readonly outside_scope_member_count: number;
    readonly limits: Readonly<Record<string, number>>;
  };
  readonly deterministic: {
    readonly status: string;
    readonly errors: readonly QualityFinding[];
    readonly warnings: readonly QualityFinding[];
    readonly members: readonly Readonly<Record<string, unknown>>[];
  };
  readonly advisor: {
    readonly required: boolean;
    readonly status: string;
    readonly model_call_id?: string | null;
    readonly error_code?: string | null;
    readonly model?: string | null;
    readonly usage?: Readonly<Record<string, unknown>> | null;
    readonly summary?: string | null;
    readonly findings?: readonly QualityFinding[];
  };
  readonly created_at: string;
  readonly expires_at: string;
  readonly report_digest: string;
}

export interface InspectionView {
  readonly inspection_id: string;
  readonly revision: number;
  readonly subject: QualitySubject;
  readonly policy: { readonly id: string; readonly version: number; readonly policy_digest: string; readonly rules_digest: string };
  readonly status: string;
  readonly stage: string;
  readonly verdict: string | null;
  readonly cancel_requested: boolean;
  readonly validity: string | null;
  readonly error: { readonly code: string; readonly message: string; readonly retryable?: boolean } | null;
  readonly report: QualityReport | null;
  readonly advisor: { readonly required: boolean; readonly status: string; readonly usage?: Readonly<Record<string, unknown>> | null };
  readonly created_at: string;
  readonly updated_at: string;
}

export interface SubmitReceipt {
  readonly inspection_id: string;
  readonly status: string;
  readonly created: boolean;
}

type SomeRecord = Record<string, unknown>;

function record(value: unknown): value is SomeRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function text(value: unknown): value is string {
  return typeof value === "string";
}

function validPolicy(raw: unknown): raw is QualityPolicy {
  if (!record(raw) || !text(raw.id) || typeof raw.version !== "number") return false;
  if (!text(raw.policy_digest) || !text(raw.rules_digest) || !text(raw.scope)) return false;
  if (typeof raw.report_ttl_seconds !== "number" || typeof raw.warnings_block_pass !== "boolean") return false;
  return record(raw.advisor) && text(raw.advisor.mode) && record(raw.limits);
}

function validSubject(raw: unknown): raw is QualitySubject {
  return record(raw) && text(raw.kind) && text(raw.id) && text(raw.digest);
}

function validSummary(raw: unknown): raw is InspectionSummary {
  if (!record(raw) || !text(raw.id) || !validSubject(raw.subject) || !record(raw.policy)) return false;
  if (!text(raw.policy.id) || !text(raw.status) || !text(raw.created_at) || !text(raw.updated_at)) return false;
  if (!(raw.verdict === null || text(raw.verdict)) || !(raw.validity === null || text(raw.validity))) return false;
  return record(raw.advisor) && text(raw.advisor.status);
}

/** 拒绝无法安全渲染的策略目录响应。 */
export function decodePolicies(raw: unknown): readonly QualityPolicy[] {
  if (!record(raw) || !Array.isArray(raw.items) || !raw.items.every(validPolicy)) {
    throw new Error("质检策略目录响应格式无效");
  }
  return raw.items;
}

/** 拒绝缺少列表或游标字段的分页响应。 */
export function decodeInspectionPage(raw: unknown): InspectionPage {
  if (!record(raw) || !Array.isArray(raw.items) || !raw.items.every(validSummary)) {
    throw new Error("质检检查列表响应格式无效");
  }
  if (!(raw.next_cursor === null || text(raw.next_cursor))) throw new Error("质检分页游标无效");
  return raw as unknown as InspectionPage;
}

function nullableRecord<T>(raw: unknown): T | null {
  return raw === null ? null : record(raw) ? raw as T : null;
}

/** 解码检查详情；报告内部保持原样，渲染时逐字段做可选保护。 */
export function decodeInspectionView(raw: unknown): InspectionView {
  if (!record(raw) || !text(raw.inspection_id) || typeof raw.revision !== "number") throw new Error("质检检查详情格式无效");
  if (!validSubject(raw.subject) || !record(raw.policy) || !text(raw.policy.id) || typeof raw.policy.version !== "number") {
    throw new Error("质检检查详情格式无效");
  }
  if (!text(raw.policy.policy_digest) || !text(raw.policy.rules_digest) || !text(raw.status) || !text(raw.stage)) {
    throw new Error("质检检查详情格式无效");
  }
  if (!text(raw.created_at) || !text(raw.updated_at) || typeof raw.cancel_requested !== "boolean") {
    throw new Error("质检检查详情格式无效");
  }
  if (!record(raw.advisor) || typeof raw.advisor.required !== "boolean" || !text(raw.advisor.status)) {
    throw new Error("质检顾问状态格式无效");
  }
  if (!(raw.verdict === null || text(raw.verdict)) || !(raw.validity === null || text(raw.validity))) {
    throw new Error("质检检查结论格式无效");
  }
  if (raw.report !== null) {
    const report = raw.report;
    if (!record(report) || !text(report.verdict) || !record(report.coverage) || !record(report.deterministic) || !record(report.advisor)) {
      throw new Error("质检报告格式无效");
    }
  }
  const error = nullableRecord<{ code: string; message: string; retryable?: boolean }>(raw.error);
  if (raw.error !== null && (!error || !text(error.code) || !text(error.message))) throw new Error("质检失败信息格式无效");
  return raw as unknown as InspectionView;
}

/** 解码提交回执。 */
export function decodeSubmitReceipt(raw: unknown): SubmitReceipt {
  if (!record(raw) || !text(raw.inspection_id) || !text(raw.status) || typeof raw.created !== "boolean") {
    throw new Error("质检提交回执格式无效");
  }
  return raw as unknown as SubmitReceipt;
}
