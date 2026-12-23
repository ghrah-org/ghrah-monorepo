import assert from "node:assert/strict";
import test from "node:test";
import type { ObserverHost } from "@ghrah/observer-web/host";
import { createQualityApi, isAbortError, newIdempotencyKey, qualityErrorMessage } from "../src/api.ts";
import { decodeInspectionPage, decodeInspectionView, decodePolicies, decodeSubmitReceipt } from "../src/model.ts";

const DIGEST = "sha256:" + "a".repeat(64);
const SUBJECT = { kind: "ability_candidate", id: "cand-1", digest: DIGEST };
const POLICY = {
  id: "structure.v1", version: 1, policy_digest: "p".repeat(64), rules_digest: "r".repeat(64), scope: "skill_text",
  warnings_block_pass: false, advisor: { mode: "disabled" }, limits: { max_skill_members: 16, max_member_bytes: 65536 }, report_ttl_seconds: 86400,
};
const SUMMARY = {
  id: "insp-1", subject: SUBJECT, policy: { id: "structure.v1" }, status: "queued", verdict: null, validity: null,
  created_at: "2026-12-22T07:00:00Z", updated_at: "2026-12-22T07:00:00Z", advisor: { status: "not_required" },
};
const VIEW = {
  inspection_id: "insp-1", revision: 1, subject: SUBJECT,
  policy: { id: "structure.v1", version: 1, policy_digest: "p".repeat(64), rules_digest: "r".repeat(64) },
  status: "queued", stage: "queued", verdict: null, cancel_requested: false, validity: null, error: null, report: null,
  advisor: { required: false, status: "not_required" }, created_at: "2026-12-22T07:00:00Z", updated_at: "2026-12-22T07:00:00Z",
};

function fakeHost(response: unknown) {
  const calls: { path: string; method?: string; body?: unknown; signal?: AbortSignal }[] = [];
  const host = {
    async request(path: string, method?: string, options?: { body?: unknown; signal?: AbortSignal }) {
      calls.push({ path, method, ...(options?.body !== undefined ? { body: options.body } : {}), ...(options?.signal ? { signal: options.signal } : {}) });
      return response;
    },
  } as unknown as ObserverHost;
  return { host, calls };
}

test("策略目录与检查列表只访问质检自己的命名空间", async () => {
  const policies = fakeHost({ items: [POLICY] });
  assert.deepEqual(await createQualityApi(policies.host).policies(), [POLICY]);
  assert.deepEqual(policies.calls, [{ path: "/api/quality/policies/list", method: "POST", body: {} }]);

  const page = fakeHost({ items: [SUMMARY], next_cursor: "next-1" });
  const result = await createQualityApi(page.host).list({ status: "running", cursor: "cur", limit: 10 });
  assert.equal(result.next_cursor, "next-1");
  assert.deepEqual(page.calls[0], {
    path: "/api/quality/inspections/list", method: "POST",
    body: { limit: 10, cursor: "cur", status: "running", verdict: null, policy_id: null, subject_id: null },
  });
});

test("详情请求携带 AbortSignal，提交与取消发送完整幂等载荷", async () => {
  const view = fakeHost(VIEW);
  const controller = new AbortController();
  const api = createQualityApi(view.host);
  assert.equal((await api.get("insp-1", controller.signal)).inspection_id, "insp-1");
  assert.equal(view.calls[0]?.signal, controller.signal);
  assert.deepEqual(view.calls[0]?.body, { inspection_id: "insp-1" });

  const submit = fakeHost({ inspection_id: "insp-1", status: "queued", created: true });
  await createQualityApi(submit.host).submit({ idempotencyKey: "quality-ui:key-1", subject: SUBJECT, policyId: "structure.v1" });
  assert.deepEqual(submit.calls[0], {
    path: "/api/quality/inspections/submit", method: "POST",
    body: { idempotency_key: "quality-ui:key-1", subject: SUBJECT, policy_id: "structure.v1" },
  });

  const cancel = fakeHost({ ...VIEW, cancel_requested: true, revision: 2 });
  await createQualityApi(cancel.host).cancel({ inspectionId: "insp-1", expectedRevision: 1, idempotencyKey: "quality-ui:cancel-1" });
  assert.deepEqual(cancel.calls[0]?.body, { inspection_id: "insp-1", expected_revision: 1, idempotency_key: "quality-ui:cancel-1" });
});

test("幂等键适合作为协议键且每次生成不同", () => {
  const first = newIdempotencyKey();
  const second = newIdempotencyKey();
  assert.notEqual(first, second);
  assert.match(first, /^quality-ui:[A-Za-z0-9._:-]{8,120}$/);
});

test("错误展示保留稳定错误码而不包含堆栈", () => {
  assert.equal(qualityErrorMessage({ message: "快照摘要不一致", code: "DIGEST_MISMATCH" }), "快照摘要不一致（DIGEST_MISMATCH）");
  assert.equal(qualityErrorMessage({ message: "DIGEST_MISMATCH", code: "DIGEST_MISMATCH" }), "DIGEST_MISMATCH");
  assert.equal(qualityErrorMessage(null), "质检请求失败，请稍后重试");
  assert.equal(qualityErrorMessage({ message: "  ", code: "" }, "备用说明"), "备用说明");
  assert.equal(isAbortError({ name: "AbortError" }), true);
  assert.equal(isAbortError(new Error("x")), false);
});

test("响应解码拒绝缺字段或类型错误的数据", () => {
  assert.deepEqual(decodePolicies({ items: [POLICY] }), [POLICY]);
  assert.throws(() => decodePolicies({}), /策略目录响应格式无效/);
  assert.throws(() => decodePolicies({ items: [{ ...POLICY, advisor: null }] }), /策略目录响应格式无效/);
  assert.equal(decodeInspectionPage({ items: [SUMMARY], next_cursor: null }).items.length, 1);
  assert.throws(() => decodeInspectionPage({ items: [{ ...SUMMARY, subject: { id: "x" } }], next_cursor: null }), /检查列表响应格式无效/);
  assert.throws(() => decodeInspectionPage({ items: [], next_cursor: 3 }), /分页游标无效/);
  assert.equal(decodeInspectionView(VIEW).inspection_id, "insp-1");
  assert.throws(() => decodeInspectionView({ ...VIEW, status: null }), /检查详情格式无效/);
  assert.throws(() => decodeInspectionView({ ...VIEW, report: { verdict: "pass" } }), /报告格式无效/);
  assert.deepEqual(decodeSubmitReceipt({ inspection_id: "insp-1", status: "queued", created: false }), { inspection_id: "insp-1", status: "queued", created: false });
  assert.throws(() => decodeSubmitReceipt({ inspection_id: "insp-1", created: true }), /提交回执格式无效/);
});
