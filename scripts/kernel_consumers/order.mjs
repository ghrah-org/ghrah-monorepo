// SPDX-License-Identifier: Apache-2.0
// 订单服务通过 Go 校验传输内容，通过 Python 回调验证同步声明。
import assert from "node:assert/strict";
import { writeFile } from "node:fs/promises";
import { join } from "node:path";
import { connectWorker, jsonPayloads, KernelError, Provider, ProviderFault } from "@ghrah/kernel-node";

const { caller, configuration, enrollment, providerEndpoint } = await connectWorker(jsonPayloads);
assert.equal(caller.session.rpc_dependency_v1, true);
const schemes = [
  { name: "lifecycle", contract: "ghrah.service-lifecycle/v1", actions: ["ready"] },
  { name: "orders", contract: "example.orders/v1", actions: ["submit", "read", "callback"] },
];
const orders = new Map();
let held;

async function open(path, action) {
  return (await caller.open(path, { actions: [action] })).handle_id;
}

async function nested(context, mode) {
  if (mode === "independent") {
    const fresh = await open("/rpc/python", "audit");
    try {
      return await caller.call(fresh, "audit", "record", { context });
    } finally {
      await caller.closeReference(fresh);
    }
  }
  if (mode === "reject") {
    try {
      await caller.call(held, "audit", "record", { context });
    } catch (error) {
      if (!(error instanceof KernelError) || error.code !== "WAIT_CYCLE") throw error;
      assert.equal(error.receipt, undefined);
      return error.code;
    }
    throw new Error("意外执行了同步回调");
  }
  assert.equal(mode, "withdraw");
  const id = await caller.invoke(held, "audit", "record");
  try {
    const result = await caller.wait(id, 2000, { context });
    assert.deepEqual(await caller.wait(id), result);
    return [id, result.settlement_state, result.dispatch_fact, result.effect_evidence,
      result.call_error.code];
  } finally {
    await caller.closeReference(id);
  }
}

async function roundTrip(context, mode) {
  held = await open("/rpc/python", "audit");
  try {
    const outcome = await caller.call(held, "audit", { mode }, { context });
    // 同一对象再读会排在所有先前的写入之后。
    return [outcome, await caller.call(held, "audit", "count", { context })];
  } finally {
    await caller.closeReference(held);
    held = undefined;
  }
}

async function submit(context, input, signal) {
  if (input.hold) {
    assert.ok(["cancel", "revoke"].includes(input.id));
    const aborted = new Promise(resolve => {
      if (signal.aborted) resolve();
      else signal.addEventListener("abort", resolve, { once: true });
    });
    await writeFile(join(configuration.exchange, input.id + ".entered"), "1");
    await aborted;
    await writeFile(join(configuration.exchange, input.id + ".aborted"), "1");
    throw new ProviderFault("CANCELLED", "已停止，未入账", "NO_EFFECT");
  }
  const { id, data, amount } = input;
  assert.equal(context.principal, '["ghrah","python"]');
  assert.ok(Number.isSafeInteger(amount) && amount > 0);
  const go = await open("/rpc/go", "echo");
  try {
    const checked = await caller.call(go, "echo", { id, data, principal: "forged" }, { context });
    assert.deepEqual(checked, { id, data, service: "go", principal: '["ghrah","node"]' });
  } finally {
    await caller.closeReference(go);
  }
  // 检查票据到登记之间不让出执行权，重复提交不得再次写入。
  const old = orders.get(id);
  if (old) {
    if (old.data !== data || old.amount !== amount || old.owner !== context.principal) {
      throw new ProviderFault("CONFLICT", "订单内容不一致", "NO_EFFECT");
    }
    return { value: old, effect: "NO_EFFECT" };
  }
  const value = { id, data, amount, owner: context.principal };
  orders.set(id, value);
  return { value, effect: "EFFECT_OCCURRED" };
}

const provider = new Provider(providerEndpoint, {
  enrollment, schemes, payloads: jsonPayloads,
  open({ principal }, path) {
    const grant = configuration.entry_grants[principal];
    if (!grant || path !== "/") throw new ProviderFault("ACCESS_DENIED", "未授权", "NO_EFFECT");
    return { result: "opened", provider_object_id: "orders", actions: ["submit", "read", "callback"],
      grant: { ...grant, expiry: Infinity } };
  },
  async invoke(context, action, input, signal) {
    if (action === "ready") return { value: { status: "ready" }, effect: "NO_EFFECT" };
    if (action === "submit") return submit(context, input, signal);
    if (action === "callback") {
      const effect = (input.begin ?? input.mode) === "independent" ? "EFFECT_OCCURRED" : "NO_EFFECT";
      const value = input.begin
        ? await roundTrip(context, input.begin)
        : await nested(context, input.mode);
      return { value, effect };
    }
    return { value: [...orders.values()], effect: "NO_EFFECT" };
  },
});
try {
  await provider.serve();
} finally {
  await caller.close();
}
