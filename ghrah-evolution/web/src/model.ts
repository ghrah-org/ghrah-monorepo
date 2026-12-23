/** 自进化线格式与纯展示派生；不信任服务端的未知枚举，始终保留中性提示。 */
export interface SourceInput {
  readonly project_id: string;
  readonly agent_id: string;
  readonly branch_id: string;
  readonly execution_generation: number;
  readonly through_turn_id: string;
}

export interface TargetInput {
  readonly kind: "ability_version";
  readonly id: string;
  readonly digest: string;
  readonly member: string;
}

export interface EvolutionPolicy {
  readonly id: string;
  readonly version: number;
  readonly policy_digest: string;
  readonly generator: string;
  readonly max_candidates: number;
  readonly quality_policy_id: string;
  readonly fallback_generator?: string;
  readonly model_purpose?: string;
  readonly max_output_tokens?: number;
  readonly timeout_seconds?: number;
}

export interface RunSummary {
  readonly id: string;
  readonly status: string;
  readonly stage: string;
  readonly target_id: string | null;
  readonly target_member: string | null;
  readonly policy_id: string;
  readonly candidate_count: number;
  readonly created_at: string;
  readonly updated_at: string;
}

export interface RunPage {
  readonly items: readonly RunSummary[];
  readonly next_cursor: string | null;
}

export interface CandidateSummary {
  readonly candidate_id: string;
  readonly ordinal: number;
  readonly generator: string;
  readonly stage: string;
  readonly headline: string;
  readonly eligible: boolean;
  readonly review: string;
  readonly publication: string;
  readonly revision: number;
}

export interface EvidenceSummary {
  readonly status: string;
  readonly digest: string | null;
  readonly item_count: number;
  readonly redactions: number;
  readonly omitted_count: number;
  readonly modeled_seqs: readonly number[];
}

export interface ExperienceUnit {
  readonly id?: string;
  readonly kind: string;
  readonly target?: boolean;
  readonly target_member?: string | null;
  readonly evidence_seqs: readonly number[];
  readonly payload?: Readonly<Record<string, unknown>>;
}

export interface RunView {
  readonly run_id: string;
  readonly revision: number;
  readonly status: string;
  readonly stage: string;
  readonly cancel_requested: boolean;
  readonly error: { readonly code?: string; readonly message?: string; readonly retryable?: boolean } | null;
  readonly source: SourceInput;
  readonly target: TargetInput;
  readonly policy: { readonly id: string; readonly version: number; readonly policy_digest: string };
  readonly generation: { readonly requested?: string; readonly used?: string | null; readonly degraded_reason?: string | null };
  readonly evidence: EvidenceSummary | null;
  readonly units: readonly ExperienceUnit[];
  readonly candidates: readonly CandidateSummary[];
  readonly error_codes: readonly string[];
  readonly created_at: string;
  readonly updated_at: string;
}

export interface GateCheck {
  readonly code: string;
  readonly status: string;
  readonly reason_code?: string;
  readonly detail?: string;
}

export interface CandidateView {
  readonly candidate_id: string;
  readonly run_id: string;
  readonly ordinal: number;
  readonly revision: number;
  readonly generator: string;
  readonly target_member: string;
  readonly baseline: { readonly ability_version_id: string; readonly digest: string };
  readonly diagnosis: string;
  readonly evidence_seqs: readonly number[];
  readonly diagnosis_evidence: readonly { readonly seq: number; readonly kind: string; readonly role?: string; readonly text?: string }[];
  readonly draft: Readonly<Record<string, unknown>>;
  readonly diff: { readonly format: string; readonly base_sha256: string; readonly new_sha256: string; readonly text: string } | null;
  readonly stage: {
    readonly state: string;
    /** 服务端权威存储阶段；state 为按事实派生的界面阶段。 */
    readonly execution_state?: string;
    readonly invalid_reason: string | null;
    readonly core_candidate_id: string | null;
    readonly core_candidate_digest: string | null;
    readonly changed_paths: readonly string[];
    readonly error_code: string | null;
  };
  readonly assessment: {
    readonly id: string;
    readonly status: string;
    readonly inspection_id?: string | null;
    readonly report_id?: string | null;
    readonly report_digest?: string | null;
    readonly verdict?: string | null;
    readonly policy_id?: string | null;
    readonly report_created_at?: string | null;
    readonly expires_at?: string | null;
    readonly fresh?: boolean;
    readonly report?: Readonly<Record<string, unknown>> | null;
  } | null;
  readonly gate: {
    readonly evaluation_id: string;
    readonly digest: string;
    readonly eligible: boolean;
    readonly reasons: readonly string[];
    readonly checks: readonly GateCheck[];
    readonly behavior: string;
    readonly human_approval_required: boolean;
    readonly automatic_publication_allowed: boolean;
  } | null;
  readonly review: {
    readonly decision: string;
    readonly id: string;
    readonly reviewer: string;
    readonly note?: string | null;
    readonly gate_digest: string;
    readonly created_at: string;
  } | null;
  readonly publication: {
    readonly request_id: string | null;
    readonly status: string;
    readonly version: string | Readonly<Record<string, unknown>> | null;
    readonly error: { readonly code?: string; readonly message?: string } | null;
  };
  readonly assessments_history: readonly { readonly id: string; readonly status: string; readonly verdict?: string | null; readonly error_code?: string | null }[];
  readonly created_at: string;
  readonly updated_at: string;
}

export interface EvolutionListFilter {
  readonly status?: string;
  readonly cursor?: string | null;
  readonly limit?: number;
  readonly policyId?: string | null;
  readonly targetId?: string | null;
}

export interface SubmitRunInput {
  readonly idempotencyKey: string;
  readonly source: SourceInput;
  readonly target: TargetInput;
  readonly policyId: string;
}

export interface CandidateActionInput {
  readonly candidateId: string;
  readonly expectedRevision: number;
  readonly idempotencyKey: string;
}
export interface ReviewActionInput extends CandidateActionInput {
  readonly expectedGateDigest: string;
  readonly note?: string;
}
export interface PublishActionInput extends ReviewActionInput {
  readonly reviewId: string;
}

export interface SubmitReceipt {
  readonly run_id: string;
  readonly status: string;
  readonly created: boolean;
}

/** 请求级失败，保留服务端稳定错误码而不复制堆栈。 */
export class EvolutionRequestError extends Error {
  readonly code: string;
  readonly details: Readonly<Record<string, unknown>>;
  constructor(code: string, message: string, details: Readonly<Record<string, unknown>> = {}) {
    super(message);
    this.name = "EvolutionRequestError";
    this.code = code;
    this.details = details;
  }
}

type SomeRecord = Record<string, unknown>;
function isRecord(value: unknown): value is SomeRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
function asRecord(value: unknown): SomeRecord {
  return isRecord(value) ? value : {};
}
function stringValue(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}
function numberValue(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}
function listOf<T>(value: unknown, decode: (item: SomeRecord) => T): readonly T[] {
  return Array.isArray(value) ? value.filter(isRecord).map(decode) : [];
}
function strings(value: unknown): readonly string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}
function numbers(value: unknown): readonly number[] {
  return Array.isArray(value) ? value.filter((item): item is number => typeof item === "number") : [];
}
function optionalString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}
function redactionCount(value: unknown): number {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (!isRecord(value)) return 0;
  return Object.values(value).reduce<number>((total, count) => total + (typeof count === "number" && Number.isFinite(count) ? count : 0), 0);
}
const ACTIVE_RUN = new Set(["queued", "running"]);
const ACTIVE_ASSESSMENT = new Set(["submitting", "pending"]);
const ACTIVE_PUBLICATION = new Set(["queued", "sending"]);

export function isActiveStatus(status: string): boolean {
  return ACTIVE_RUN.has(status);
}
export function isCandidatePending(candidate: CandidateView): boolean {
  return ACTIVE_ASSESSMENT.has(candidate.assessment?.status ?? "") || ACTIVE_PUBLICATION.has(candidate.publication.status);
}

export function decodePolicies(value: unknown): readonly EvolutionPolicy[] {
  const items = asRecord(value).items;
  if (!Array.isArray(items)) throw new EvolutionRequestError("INVALID_RESPONSE", "策略目录响应格式不正确");
  return listOf(items, (item) => ({
    id: stringValue(item.id), version: numberValue(item.version), policy_digest: stringValue(item.policy_digest),
    generator: stringValue(item.generator), max_candidates: numberValue(item.max_candidates, 1),
    quality_policy_id: stringValue(item.quality_policy_id),
    ...(typeof item.fallback_generator === "string" ? { fallback_generator: item.fallback_generator } : {}),
    ...(typeof item.model_purpose === "string" ? { model_purpose: item.model_purpose } : {}),
    ...(typeof item.max_output_tokens === "number" ? { max_output_tokens: item.max_output_tokens } : {}),
    ...(typeof item.timeout_seconds === "number" ? { timeout_seconds: item.timeout_seconds } : {}),
  })).filter((item) => item.id !== "");
}

export function decodeRunPage(value: unknown): RunPage {
  const source = asRecord(value);
  if (!Array.isArray(source.items)) throw new EvolutionRequestError("INVALID_RESPONSE", "运行列表响应格式不正确");
  return {
    items: listOf(source.items, (item) => ({
      id: stringValue(item.id), status: stringValue(item.status, "unknown"), stage: stringValue(item.stage, "unknown"),
      target_id: optionalString(item.target_id), target_member: optionalString(item.target_member), policy_id: stringValue(item.policy_id),
      candidate_count: numberValue(item.candidate_count), created_at: stringValue(item.created_at), updated_at: stringValue(item.updated_at),
    })),
    next_cursor: optionalString(source.next_cursor),
  };
}

export function decodeRunView(value: unknown): RunView {
  const source = asRecord(value);
  const runId = stringValue(source.run_id) || stringValue(source.id);
  if (!runId || typeof source.status !== "string") throw new EvolutionRequestError("INVALID_RESPONSE", "运行详情响应格式不正确");
  const rawSource = asRecord(source.source);
  const rawTarget = asRecord(source.target);
  const rawPolicy = asRecord(source.policy);
  const rawGeneration = asRecord(source.generation);
  const rawEvidence = isRecord(source.evidence) ? source.evidence : null;
  const error = isRecord(source.error) ? { code: optionalString(source.error.code) ?? undefined, message: optionalString(source.error.message) ?? undefined, retryable: source.error.retryable === true } : null;
  return {
    run_id: runId, revision: numberValue(source.revision, 1), status: source.status, stage: stringValue(source.stage, "unknown"),
    cancel_requested: source.cancel_requested === true, error,
    source: { project_id: stringValue(rawSource.project_id), agent_id: stringValue(rawSource.agent_id), branch_id: stringValue(rawSource.branch_id), execution_generation: numberValue(rawSource.execution_generation), through_turn_id: stringValue(rawSource.through_turn_id) },
    target: { kind: "ability_version", id: stringValue(rawTarget.id), digest: stringValue(rawTarget.digest), member: stringValue(rawTarget.member) },
    policy: { id: stringValue(rawPolicy.id) || stringValue(source.policy_id), version: numberValue(rawPolicy.version, numberValue(source.policy_version)), policy_digest: stringValue(rawPolicy.policy_digest) || stringValue(source.policy_digest) },
    generation: { requested: optionalString(rawGeneration.requested) ?? undefined, used: optionalString(rawGeneration.used), degraded_reason: optionalString(rawGeneration.degraded_reason) },
    evidence: rawEvidence ? { status: stringValue(rawEvidence.status, "unknown"), digest: optionalString(rawEvidence.digest), item_count: numberValue(rawEvidence.item_count), redactions: redactionCount(rawEvidence.redactions), omitted_count: numberValue(rawEvidence.omitted_count), modeled_seqs: numbers(rawEvidence.modeled_seqs) } : null,
    units: listOf(source.units, (unit) => ({ ...(typeof unit.id === "string" ? { id: unit.id } : {}), kind: stringValue(unit.kind, "unknown"), ...(typeof unit.target === "boolean" ? { target: unit.target } : {}), target_member: optionalString(unit.target_member), evidence_seqs: numbers(unit.evidence_seqs), ...(isRecord(unit.payload) ? { payload: unit.payload } : {}) })),
    candidates: listOf(source.candidates, (candidate) => ({ candidate_id: stringValue(candidate.candidate_id), ordinal: numberValue(candidate.ordinal), generator: stringValue(candidate.generator), stage: stringValue(candidate.stage, "unknown"), headline: stringValue(candidate.headline), eligible: candidate.eligible === true, review: stringValue(candidate.review, "pending"), publication: stringValue(candidate.publication, "not_requested"), revision: numberValue(candidate.revision, 1) })),
    error_codes: strings(source.error_codes), created_at: stringValue(source.created_at), updated_at: stringValue(source.updated_at),
  };
}

export function decodeCandidate(value: unknown): CandidateView {
  const source = asRecord(value);
  const id = stringValue(source.candidate_id);
  if (!id || typeof source.stage !== "object" || source.stage === null) throw new EvolutionRequestError("INVALID_RESPONSE", "候选详情响应格式不正确");
  const rawStage = asRecord(source.stage);
  const rawBaseline = asRecord(source.baseline);
  const rawDiff = isRecord(source.diff) ? source.diff : null;
  const rawAssessment = isRecord(source.assessment) ? source.assessment : null;
  const rawGate = isRecord(source.gate) ? source.gate : null;
  const rawReview = isRecord(source.review) ? source.review : null;
  const rawPublication = asRecord(source.publication);
  const errorRecord = (v: unknown) => isRecord(v) ? { code: optionalString(v.code) ?? undefined, message: optionalString(v.message) ?? undefined } : null;
  return {
    candidate_id: id, run_id: stringValue(source.run_id), ordinal: numberValue(source.ordinal), revision: numberValue(source.revision, 1), generator: stringValue(source.generator), target_member: stringValue(source.target_member),
    baseline: { ability_version_id: stringValue(rawBaseline.ability_version_id), digest: stringValue(rawBaseline.digest) },
    diagnosis: stringValue(source.diagnosis), evidence_seqs: numbers(source.evidence_seqs),
    diagnosis_evidence: listOf(source.diagnosis_evidence, (item) => ({ seq: numberValue(item.seq), kind: stringValue(item.kind, "message"), role: optionalString(item.role) ?? undefined, text: optionalString(item.text) ?? undefined })),
    draft: asRecord(source.draft),
    diff: rawDiff ? { format: stringValue(rawDiff.format, "unified"), base_sha256: stringValue(rawDiff.base_sha256), new_sha256: stringValue(rawDiff.new_sha256), text: stringValue(rawDiff.text) } : null,
    stage: { state: stringValue(rawStage.state, "invalid"), ...(typeof rawStage.execution_state === "string" ? { execution_state: rawStage.execution_state } : {}), invalid_reason: optionalString(rawStage.invalid_reason), core_candidate_id: optionalString(rawStage.core_candidate_id), core_candidate_digest: optionalString(rawStage.core_candidate_digest), changed_paths: strings(rawStage.changed_paths), error_code: optionalString(rawStage.error_code) },
    assessment: rawAssessment ? { id: stringValue(rawAssessment.id), status: stringValue(rawAssessment.status, "unknown"), inspection_id: optionalString(rawAssessment.inspection_id), report_id: optionalString(rawAssessment.report_id), report_digest: optionalString(rawAssessment.report_digest), verdict: optionalString(rawAssessment.verdict), policy_id: optionalString(rawAssessment.policy_id), report_created_at: optionalString(rawAssessment.report_created_at), expires_at: optionalString(rawAssessment.expires_at), fresh: rawAssessment.fresh === true, report: isRecord(rawAssessment.report) ? rawAssessment.report : null } : null,
    gate: rawGate ? { evaluation_id: stringValue(rawGate.evaluation_id), digest: stringValue(rawGate.digest) || stringValue(rawGate.evaluation_digest), eligible: rawGate.eligible === true, reasons: strings(rawGate.reasons), checks: listOf(rawGate.checks, (check) => ({ code: stringValue(check.code), status: stringValue(check.status, "unknown"), ...(typeof check.reason_code === "string" ? { reason_code: check.reason_code } : {}), ...(typeof check.detail === "string" ? { detail: check.detail } : {}) })), behavior: stringValue(rawGate.behavior, "not_run"), human_approval_required: rawGate.human_approval_required === true, automatic_publication_allowed: rawGate.automatic_publication_allowed === true } : null,
    review: rawReview ? { decision: stringValue(rawReview.decision), id: stringValue(rawReview.id) || stringValue(rawReview.review_id), reviewer: stringValue(rawReview.reviewer), note: optionalString(rawReview.note), gate_digest: stringValue(rawReview.gate_digest), created_at: stringValue(rawReview.created_at) } : null,
    publication: { request_id: optionalString(rawPublication.request_id), status: stringValue(rawPublication.status, "not_requested"), version: typeof rawPublication.version === "string" || isRecord(rawPublication.version) ? rawPublication.version : null, error: errorRecord(rawPublication.error) },
    assessments_history: listOf(source.assessments_history, (item) => ({ id: stringValue(item.id), status: stringValue(item.status, "unknown"), verdict: optionalString(item.verdict), error_code: optionalString(item.error_code) })),
    created_at: stringValue(source.created_at), updated_at: stringValue(source.updated_at),
  };
}

export function decodeSubmitReceipt(value: unknown): SubmitReceipt {
  const source = asRecord(value);
  const id = stringValue(source.run_id) || stringValue(source.id);
  if (!id) throw new EvolutionRequestError("INVALID_RESPONSE", "提交响应缺少运行标识");
  return { run_id: id, status: stringValue(source.status, "queued"), created: source.created !== false };
}

const GENERATION = /^[1-9][0-9]{0,8}$/;
const SKILL_MEMBER = /^skills\/[a-z0-9]+(?:-[a-z0-9]+)*\/SKILL\.md$/;
const DIGEST = /^sha256:[0-9a-f]{64}$/;
const ID = /^[A-Za-z0-9._:-]{1,128}$/;

/** 校验固定执行代五字段；不接受 latest、最近 N 条等可变引用。 */
export function validateSource(input: SourceInput): Partial<Record<keyof SourceInput, string>> {
  const errors: Partial<Record<keyof SourceInput, string>> = {};
  if (!ID.test(input.project_id)) errors.project_id = "请输入项目 ID（1–128 位字母、数字或 . _ : -）";
  if (!ID.test(input.agent_id)) errors.agent_id = "请输入 Agent ID";
  if (!ID.test(input.branch_id)) errors.branch_id = "请输入分支 ID";
  if (!GENERATION.test(String(input.execution_generation))) errors.execution_generation = "执行代必须是大于 0 的整数";
  if (!ID.test(input.through_turn_id)) errors.through_turn_id = "请输入固定的截止 Turn ID";
  return errors;
}

export function validateTarget(input: TargetInput): Partial<Record<keyof TargetInput, string>> {
  const errors: Partial<Record<keyof TargetInput, string>> = {};
  if (!ID.test(input.id)) errors.id = "请输入已发布的 Ability 版本 ID";
  if (!DIGEST.test(input.digest)) errors.digest = "请输入完整的小写 sha256 摘要";
  if (!SKILL_MEMBER.test(input.member)) errors.member = "成员须为 skills/<name>/SKILL.md";
  return errors;
}

/** 每次开始新命令生成一个幂等键；网络超时重发必须复用原键。 */
export function newIdempotencyKey(scope: string): string {
  const random = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `evolution-ui:${scope}:${random}`.slice(0, 128);
}
