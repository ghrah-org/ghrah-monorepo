import assert from "node:assert/strict";
import test from "node:test";
import type { ObserverHost } from "@ghrah/observer-web/host";
import { EvolutionApi } from "../src/api.ts";
import {
  decodeCandidate, decodePolicies, decodeRunPage, decodeRunView, decodeSubmitReceipt,
  isActiveStatus, isCandidatePending, EvolutionRequestError, newIdempotencyKey, validateSource, validateTarget,
  type CandidateView,
} from "../src/model.ts";

const DIGEST = `sha256:${"a".repeat(64)}`;
const CANDIDATE_ID = "cand_abc123";
const candidate = (overrides: Partial<CandidateView> = {}): CandidateView => ({
  candidate_id: CANDIDATE_ID, run_id: "run_1", ordinal: 1, revision: 3, generator: "deterministic", target_member: "skills/reply-tone/SKILL.md",
  baseline: { ability_version_id: "ver_1", digest: DIGEST }, diagnosis: "诊断", evidence_seqs: [1], diagnosis_evidence: [{ seq: 1, kind: "message", role: "assistant", text: "示例" }],
  draft: {}, diff: { format: "unified", base_sha256: DIGEST, new_sha256: DIGEST, text: "--- a\n+++ b\n" },
  stage: { state: "awaiting_review", invalid_reason: null, core_candidate_id: "core_1", core_candidate_digest: DIGEST, changed_paths: ["skills/reply-tone/SKILL.md"], error_code: null },
  assessment: { id: "assess_1", status: "completed", inspection_id: "insp_1", report_id: "rep_1", report_digest: DIGEST, verdict: "pass", policy_id: "reviewed_text.v1", report_created_at: "2026-12-22T02:00:00Z", expires_at: "2026-12-23T02:00:00Z", fresh: true, report: null },
  gate: { evaluation_id: "gate_1", digest: DIGEST, eligible: true, reasons: [], checks: [{ code: "QUALITY_PASS", status: "passed" }], behavior: "eligible", human_approval_required: true, automatic_publication_allowed: false },
  review: null, publication: { request_id: null, status: "not_requested", version: null, error: null }, assessments_history: [], created_at: "2026-12-22T01:00:00Z", updated_at: "2026-12-22T02:00:00Z", ...overrides,
});

test("策略目录只接受启用项响应并保留版本化摘要", () => {
  const policies = decodePolicies({ items: [{ id: "default", version: 1, policy_digest: DIGEST, generator: "deterministic", max_candidates: 3, quality_policy_id: "structure.v1", timeout_seconds: 30 }] });
  assert.equal(policies.length, 1);
  assert.equal(policies[0]?.generator, "deterministic");
  assert.equal(policies[0]?.max_candidates, 3);
  assert.throws(() => decodePolicies({}), EvolutionRequestError);
});

test("运行列表响应解码并保留分页游标与空列表", () => {
  const page = decodeRunPage({ items: [{ id: "run_1", status: "running", stage: "evidence", target_id: null, target_member: "skills/a/SKILL.md", policy_id: "default", candidate_count: 1, created_at: "t0", updated_at: "t1" }], next_cursor: "opaque" });
  assert.equal(page.items[0]?.id, "run_1");
  assert.equal(page.next_cursor, "opaque");
  assert.deepEqual(decodeRunPage({ items: [], next_cursor: null }).items, []);
  assert.throws(() => decodeRunPage({ items: "bad" }), EvolutionRequestError);
});

test("运行详情兼容规范字段并派生摘要与阶段", () => {
  const view = decodeRunView({ run_id: "run_1", revision: 2, status: "running", stage: "evidence", cancel_requested: false, error: null, source: { project_id: "p", agent_id: "a", branch_id: "main", execution_generation: 2, through_turn_id: "turn-2" }, target: { kind: "ability_version", id: "ver_1", digest: DIGEST, member: "skills/a/SKILL.md" }, policy: { id: "default", version: 1, policy_digest: DIGEST }, generation: { requested: "deterministic", used: null, degraded_reason: null }, evidence: { status: null, digest: null, item_count: 0, redactions: 0, omitted_count: 0, modeled_seqs: [] }, units: [{ kind: "message", target: true, target_member: "skills/a/SKILL.md", evidence_seqs: [1, 2], payload: { t: "hi" } }], candidates: [], error_codes: [], created_at: "t0", updated_at: "t1", finished_at: null });
  assert.equal(view.run_id, "run_1");
  assert.equal(view.evidence?.status, "unknown");
  assert.equal(view.units[0]?.evidence_seqs.length, 2);
  assert.equal(isActiveStatus(view.status), true);
  assert.equal(isActiveStatus("completed"), false);
  assert.throws(() => decodeRunView({}), EvolutionRequestError);
});

test("候选详情保留质检报告新鲜度、门禁摘要、已批准与发布失败", () => {
  const view = decodeCandidate(candidate({ review: { decision: "approved", id: "rev_1", reviewer: "user", gate_digest: DIGEST, created_at: "t3" }, publication: { request_id: null, status: "failed", version: null, error: { code: "DEPENDENCY_UNAVAILABLE", message: "Core publish 未接" } } }));
  assert.equal(view.gate?.digest, DIGEST);
  assert.equal(view.assessment?.fresh, true);
  assert.equal(view.review?.decision, "approved");
  assert.equal(view.publication.error?.code, "DEPENDENCY_UNAVAILABLE");
  const legacy = decodeCandidate({ candidate_id: "c", stage: {}, gate: { evaluation_digest: "sha256:legacy" }, review: { review_id: "rev_2", decision: "rejected" } });
  assert.equal(legacy.gate?.digest, "sha256:legacy");
  assert.equal(legacy.review?.id, "rev_2");
  assert.throws(() => decodeCandidate({}), EvolutionRequestError);
});

test("活动判定只依赖进行中的运行与评估或发布状态", () => {
  assert.equal(isActiveStatus("queued"), true);
  assert.equal(isCandidatePending(candidate()), false);
  assert.equal(isCandidatePending(candidate({ assessment: { ...candidate().assessment!, status: "pending" } })), true);
  assert.equal(isCandidatePending(candidate({ publication: { request_id: "p", status: "sending", version: null, error: null } })), true);
  assert.equal(isCandidatePending(candidate({ publication: { request_id: "p", status: "failed", version: null, error: null } })), false);
});

test("提交回执必须有运行标识且识别幂等重放", () => {
  assert.deepEqual(decodeSubmitReceipt({ run_id: "run_1", status: "queued", created: false }), { run_id: "run_1", status: "queued", created: false });
  assert.throws(() => decodeSubmitReceipt({ status: "queued" }), EvolutionRequestError);
});

test("来源与目标校验拒绝可变引用、短摘要与错误成员", () => {
  assert.deepEqual(validateSource({ project_id: "project-a", agent_id: "agent_1", branch_id: "main", execution_generation: 2, through_turn_id: "turn-9" }), {});
  assert.ok(validateSource({ project_id: "", agent_id: "a", branch_id: "main", execution_generation: 0, through_turn_id: "t" }).project_id);
  assert.ok(validateSource({ project_id: "p", agent_id: "a", branch_id: "main", execution_generation: 1.5, through_turn_id: "t" }).execution_generation);
  assert.deepEqual(validateTarget({ kind: "ability_version", id: "ver_1", digest: DIGEST, member: "skills/reply-tone/SKILL.md" }), {});
  assert.ok(validateTarget({ kind: "ability_version", id: "ver_1", digest: "sha256:abc", member: "skills/reply-tone/SKILL.md" }).digest);
  assert.ok(validateTarget({ kind: "ability_version", id: "ver_1", digest: DIGEST, member: "skills/Upper/SKILL.md" }).member);
  assert.ok(validateTarget({ kind: "ability_version", id: "ver_1", digest: DIGEST, member: "skills/a/scripts/x.py" }).member);
});

test("幂等键稳定长度并带调用作用域", () => {
  const first = newIdempotencyKey("submit");
  const second = newIdempotencyKey("submit");
  assert.notEqual(first, second);
  assert.match(first, /^evolution-ui:submit:/);
  assert.ok(first.length <= 128);
});

test("API 只用同源模块路径并发送发布 gate_digest 契约", async () => {
  const calls: { path: string; method: string; body: Record<string, unknown> }[] = [];
  const host = { request: async (path: string, method: string, options: { body: Record<string, unknown> }) => { calls.push({ path, method, body: options.body }); return { publication_request_id: "pub_1", candidate_id: CANDIDATE_ID, status: "queued", revision: 4 }; } } as unknown as ObserverHost;
  const api = new EvolutionApi(host);
  await api.publish({ candidateId: CANDIDATE_ID, expectedRevision: 3, expectedGateDigest: DIGEST, reviewId: "rev_1", idempotencyKey: "evolution-ui:publish:key-1234" });
  assert.equal(calls[0]?.path, "/api/evolution/candidates/publish");
  assert.equal(calls[0]?.method, "POST");
  assert.deepEqual(calls[0]?.body, { candidate_id: CANDIDATE_ID, expected_revision: 3, gate_digest: DIGEST, review_id: "rev_1", idempotency_key: "evolution-ui:publish:key-1234" });
  await api.cancelRun({ candidateId: "run_1", expectedRevision: 2, idempotencyKey: "evolution-ui:cancel:key-1234" });
  assert.deepEqual(calls[1], { path: "/api/evolution/runs/cancel", method: "POST", body: { run_id: "run_1", expected_revision: 2, idempotency_key: "evolution-ui:cancel:key-1234" } });
});

test("真实运行线格式按类别累计脱敏并保留执行阶段", () => {
  const view = decodeRunView({ run_id: "run_real", revision: 7, status: "completed", stage: "assessing", cancel_requested: false, error: null, source: { project_id: "p", agent_id: "a", branch_id: "main", execution_generation: 2, through_turn_id: "turn-2" }, target: { kind: "ability_version", id: "ver_1", digest: DIGEST, member: "skills/a/SKILL.md" }, policy: { id: "default", version: 1, policy_digest: DIGEST }, policy_id: "default", policy_version: 1, policy_digest: DIGEST, generation: { requested: "deterministic.v1", used: "deterministic.v1", degraded_reason: null }, evidence: { status: "complete", digest: DIGEST, item_count: 2, redactions: { api_key: 1, phone: 2 }, omitted_count: 0, modeled_seqs: [] }, units: [], candidates: [], error_codes: [], created_at: "t0", updated_at: "t1" });
  assert.equal(view.evidence?.status, "complete");
  assert.equal(view.evidence?.redactions, 3);
  const legacy = decodeRunView({ ...view, evidence: { ...view.evidence!, redactions: 4 } });
  assert.equal(legacy.evidence?.redactions, 4);
  const real = decodeCandidate({ ...candidate(), generator: "deterministic.v1", stage: { state: "awaiting_review", execution_state: "staged", invalid_reason: null, core_candidate_id: "core_1", core_candidate_digest: DIGEST, changed_paths: [], error_code: null }, assessment: { ...candidate().assessment!, status: "passed" } });
  assert.equal(real.stage.state, "awaiting_review");
  assert.equal(real.stage.execution_state, "staged");
  assert.equal(real.assessment?.status, "passed");
  assert.equal(decodeCandidate({ candidate_id: "c", stage: { state: "blocked", execution_state: "invalid" } }).stage.execution_state, "invalid");
});

test("API 包装服务端稳定错误码且保留消息", async () => {
  const host = { request: async () => { throw Object.assign(new Error("门禁已经变化，请刷新"), { code: "GATE_CHANGED" }); } } as unknown as ObserverHost;
  const api = new EvolutionApi(host);
  await assert.rejects(() => api.getCandidate(CANDIDATE_ID), (error: unknown) => error instanceof EvolutionRequestError && error.code === "GATE_CHANGED" && error.message === "门禁已经变化，请刷新");
});
