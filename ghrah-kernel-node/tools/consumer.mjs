// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import * as sdk from "@ghrah/kernel-node";

assert.deepEqual(Object.keys(sdk).sort(), [
  "Caller", "Endpoint", "KernelError", "ProtocolError", "Provider", "ProviderFault",
  "connectWorker", "jsonPayloads",
]);
const sample = { message: "独立安装", values: [1, true] };
assert.deepEqual(sdk.jsonPayloads.decode(sdk.jsonPayloads.encode(sample)), sample);

// 两端同时交付时，通过继承的本地连接访问安装后的 Python Kernel。
if (process.argv[2] === "--inspect") {
  const caller = new sdk.Caller(new sdk.Endpoint(Number(process.argv[3])), sdk.jsonPayloads);
  try {
    const { readFileSync } = await import("node:fs");
    const session = await caller.hello(readFileSync(0, "utf8"));
    assert.equal(session.version, "0.3.0");
    const { handle_id } = await caller.open("/");
    const view = await caller.call(handle_id, "inspect", {});
    assert.equal(view.scope, "local");
    assert.deepEqual(view.paths, []);
    await caller.closeReference(handle_id);
    console.log(JSON.stringify(view));
  } finally {
    await caller.close();
  }
}
