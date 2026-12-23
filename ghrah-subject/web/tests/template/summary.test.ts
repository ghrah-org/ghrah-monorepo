import assert from "node:assert/strict";
import test from "node:test";
import type { ObserverHost } from "@ghrah/observer-web/host";
import { errorMessage, templatesApi } from "../../src/template-client.ts";
import { archiveTemplate, updateTemplate } from "../../src/template-receipts.ts";

const signal = new AbortController().signal;
const ref = { template_id: "a".repeat(32), revision: 1 };
const summary = {
  ...ref, is_latest: true, created_at: "2026-12-19", archived_at: null,
  metadata: { namespace: "test", name: "writer", title: "写作", tags: ["a", "b"], deprecated: false },
};
const full = {
  ...summary, metadata: { ...summary.metadata, description: "", icon: "" },
  prompt: { system_prompt: "原文" }, model: { endpoint_name: "llm", model_overrides: { a: 1, b: 2 } },
  context_policy: { max_iterations: -1, communication_timeout: 300, overrides: null, window: null },
  permission_request: {}, path_request: [], available_members: [],
};
const patch = {
  title: "写作", description: "", icon: "", deprecated: false, tags: ["b", "a", "b"],
  endpoint_name: "llm", model_overrides: { b: 2, a: 1 }, max_iterations: -1, communication_timeout: 300,
  overrides: null, window: null, available_members: [], system_prompt: "原文",
};

function scenario(...responses: unknown[]) {
  const calls: { action: string; body: unknown }[] = [];
  const api = templatesApi({
    async request(path, method, { body } = {}) {
      assert.equal(method, "POST");
      calls.push({ action: path.split("/").at(-1)!, body });
      const result = responses.shift();
      if (result instanceof Error) throw result;
      return result;
    },
  } as ObserverHost);
  return { api, calls };
}

test("新旧列表解码同一摘要，按修订读取时拒绝缺失的详情或错误身份", async () => {
  const page = (row: unknown) => ({ items: [row], next_cursor: null });
  const { api } = scenario(page(summary), page(full), summary, { ...full, revision: 2 },
    { ...full, template_id: "other" }, { ...full, model: { endpoint_name: "llm" } }, full);
  const list = await api.list("", false, false, null, signal);
  assert.deepEqual(await api.revisions(ref.template_id, signal), list.items);
  assert.equal("system_prompt" in list.items[0]!, false);
  for (let i = 0; i < 4; i++) await assert.rejects(api.get(ref, signal), TypeError);
  assert.equal((await api.get(ref, signal)).system_prompt, "原文");
});

test("历史按复合游标前进，拒绝重复游标、空页续传和其他模板", async () => {
  const page = { items: [summary], next_cursor: ref };
  const { api, calls } = scenario(page, page, { items: [], next_cursor: ref }, page);
  await assert.rejects(api.revisions(ref.template_id, signal), /游标/);
  assert.deepEqual(calls[1]?.body, { template_id: ref.template_id, cursor: ref });
  await assert.rejects(api.list("", false, false, null, signal), /游标/);
  await assert.rejects(api.revisions("other", signal), /归属/);
});

test("归档后连接断开或 413 已生效，只读回原模板，不重复写入", async () => {
  for (const error of [new TypeError("断开"), Object.assign(new Error("413"), {
    code: "MESSAGE_TOO_LARGE", effect: "PROVIDER_REPORTED_EFFECT",
  })]) {
    const { api, calls } = scenario(error, { ...full, archived_at: "2026-12-20" });
    assert.equal((await archiveTemplate(api, ref, signal)).archived_at, "2026-12-20");
    assert.deepEqual(calls, [
      { action: "archive", body: { template_id: ref.template_id, expected_revision: 1 } },
      { action: "get", body: { template_id: ref.template_id } },
    ]);
  }
});

test("拒绝、取消与核对失败均不自动重写或误报已归档", async () => {
  for (const effect of ["PROVIDER_REPORTED_NO_EFFECT", "NOT_DISPATCHED"]) {
    const error = Object.assign(new Error("拒绝"), { effect });
    const { api, calls } = scenario(error);
    await assert.rejects(archiveTemplate(api, ref, signal), /拒绝/);
    assert.equal(calls.length, 1);
  }
  const { api, calls } = scenario(new Error("断开"), full, new Error("页面已关闭"));
  await assert.rejects(archiveTemplate(api, ref, signal), /尚未确认/);
  await assert.rejects(archiveTemplate(api, ref, AbortSignal.abort()), /页面已关闭/);
  assert.deepEqual(calls.map((call) => call.action), ["archive", "get", "archive"]);
});

test("服务端报告已生效时，详情也超限仍保留提交证据", async () => {
  const error = Object.assign(new Error("413"), { code: "MESSAGE_TOO_LARGE", effect: "PROVIDER_REPORTED_EFFECT" });
  const { api } = scenario(error, new Error("无法读取详情"));
  await assert.rejects(archiveTemplate(api, ref, signal), (failure) => {
    assert.match(errorMessage(failure, "未知"), /已写入/);
    return true;
  });
});

test("更新丢回包只认可紧邻修订与完整补丁一致的结果", async () => {
  const { api, calls } = scenario(new TypeError("断开"), { ...full, revision: 2 });
  assert.equal((await updateTemplate(api, ref, patch, signal)).revision, 2);
  assert.deepEqual(calls.map((call) => call.action), ["update", "get"]);
});

test("并发更新和更新后再修订均保留草稿，不向新修订重新提交", async () => {
  for (const current of [{ ...full, revision: 2, prompt: { system_prompt: "别人" } }, { ...full, revision: 3 }]) {
    const error = Object.assign(new Error("冲突"), {
      code: "REVISION_CONFLICT", effect: "PROVIDER_REPORTED_NO_EFFECT",
    });
    const { api, calls } = scenario(error, current);
    await assert.rejects(updateTemplate(api, ref, patch, signal), { code: "REVISION_CONFLICT" });
    assert.deepEqual(calls.map((call) => call.action), ["update", "get"]);
    assert.equal(patch.system_prompt, "原文");
  }
});

test("只改标题不重写模型、上下文、审批和路径，移除拒绝规则保留正向申请", async () => {
  const paths = [{ deny: false, subpath: "docs" }, { deny: true, subpath: "tmp" }];
  const item = { ...full, path_request: paths, permission_request: { auto_approve: ["sample"] } };
  const { api, calls } = scenario(item, { ...item, revision: 2 }, { ...item, revision: 2 });
  const current = await api.get(ref, signal);
  await api.update(current, { ...patch, title: "只改标题", model_overrides: current.model_overrides }, signal);
  const config = (calls[1]!.body as { config: object }).config;
  for (const key of ["model", "context_policy", "permission_request", "path_request"]) {
    assert.equal(Object.hasOwn(config, key), false);
  }
  await api.update(current, { ...patch, path_request: current.path_request!.filter((p) => !p.deny) }, signal);
  assert.deepEqual((calls[2]!.body as { config: { path_request: unknown } }).config.path_request, [paths[0]]);
});

test("预览保留零值、旧别名及未编辑的扩展，标识冲突和无法执行的配置", async () => {
  const { changeOption, optionValue, preview } = await import("../../src/template-policy.ts");
  const old = { max_tokens: 10, unknown: { x: 1 } };
  assert.equal(optionValue(old, "max_output_tokens"), 10);
  const changed = changeOption(old, "temperature", "0");
  assert.deepEqual(changed, { ...old, temperature: 0 });
  assert.deepEqual(changeOption(changed, "max_output_tokens", "20"),
    { max_output_tokens: 20, temperature: 0, unknown: old.unknown });
  assert.equal(changeOption({ max_tokens: 10 }, "max_output_tokens", ""), null);
  const policy = preview({ ...patch, model_overrides: { ...old, temperature: 0, max_output_tokens: 20 },
    path_request: [{ deny: false }, { deny: true }], window: { size: 256 }, overrides: { include_turn_number: true } });
  assert.equal(policy.requested, 1);
  assert.equal(policy.issues.length, 5);
  assert.ok(policy.options.includes("温度 0"));
  assert.deepEqual(preview({ ...patch, window: {}, overrides: { include_turn_number: false },
    model_overrides: { extra_params: {}, top_p: 0 } }).issues, []);
});
