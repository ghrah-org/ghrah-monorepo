import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { PassThrough } from "node:stream";
import test from "node:test";
import { Caller, jsonPayloads, Provider } from "../src/index.mjs";
import { decodeEnvelope, envelope } from "../src/wire.mjs";

class TestEndpoint {
  incoming = new PassThrough({ objectMode: true });
  outgoing = new PassThrough({ objectMode: true });

  messages() { return this.incoming; }
  async send(value) { this.outgoing.write(value); }
  close() {
    this.incoming.end();
    this.outgoing.end();
  }
}

test("Caller 按请求编号匹配响应，并在连接关闭后结束等待", { timeout: 2000 }, async () => {
  const endpoint = new TestEndpoint();
  const outgoing = endpoint.outgoing[Symbol.asyncIterator]();
  const caller = new Caller(endpoint, jsonPayloads);
  const hello = caller.hello("credential");
  const { value: start } = await outgoing.next();
  assert.equal(start.meta.credential, "credential");
  assert.equal(Object.hasOwn(start.meta, "rpc_payload"), false);
  endpoint.incoming.write(envelope("response", start.req_id, { ns_root_handle: "root" }));
  await hello;

  const first = caller.open("/one");
  const second = caller.open("/two");
  const { value: requestOne } = await outgoing.next();
  const { value: requestTwo } = await outgoing.next();
  assert.equal(requestOne.meta.base, "root");
  endpoint.incoming.write(envelope("response", requestTwo.req_id, { handle_id: "two" }));
  endpoint.incoming.write(envelope("response", requestOne.req_id, { handle_id: "one" }));
  assert.deepEqual(await Promise.all([first, second]), [{ handle_id: "one" }, { handle_id: "two" }]);

  const pending = caller.open("/gone");
  const disconnected = assert.rejects(pending, { code: "DISCONNECTED" });
  endpoint.incoming.end();
  await disconnected;
  await caller.closed;
  await assert.rejects(caller.open("/gone"), { code: "DISCONNECTED" });
});

test("Caller 从内核超帧回执保留执行证据，直接关闭原调用", { timeout: 2000 }, async () => {
  const path = new URL("../../ghrah-kernel/tests/fixtures/mechanism-e1-interop.json", import.meta.url);
  const { frame } = JSON.parse(readFileSync(path))["wait result too large"];
  const reply = decodeEnvelope(Buffer.from(frame, "hex").subarray(4));
  const endpoint = new TestEndpoint();
  const outgoing = endpoint.outgoing[Symbol.asyncIterator]();
  const caller = new Caller(endpoint, jsonPayloads);
  const pending = caller.call("handle", "increment", {});
  const { value: invoke } = await outgoing.next();
  assert.equal(invoke.meta.op, "invoke");
  endpoint.incoming.write(envelope("response", invoke.req_id, { invocation_id: reply.meta.invocation_id }));
  const { value: wait } = await outgoing.next();
  assert.equal(wait.meta.op, "wait");
  assert.equal(wait.req_id, reply.req_id);
  endpoint.incoming.write(reply);
  const { value: close } = await outgoing.next();
  assert.equal(close.meta.op, "close");
  assert.equal(close.meta.reference, reply.meta.invocation_id);
  endpoint.incoming.write(envelope("response", close.req_id, { closed: true }));
  await assert.rejects(pending, {
    code: "MESSAGE_TOO_LARGE",
    receipt: { ...reply.meta, value: undefined },
  });
  await caller.close();
});

test("未协商的 Caller 拒绝引用且不调用业务解码器", { timeout: 2000 }, async () => {
  const endpoint = new TestEndpoint();
  const outgoing = endpoint.outgoing[Symbol.asyncIterator]();
  const caller = new Caller(endpoint, { decode: () => assert.fail("不可解码引用") });
  const pending = caller.wait("i");
  const { value: wait } = await outgoing.next();
  const path = new URL("../../contracts/kernel/rpc-payload/v1/e1-vectors.json", import.meta.url);
  const meta = JSON.parse(readFileSync(path))["result reference"].envelope.meta;
  endpoint.incoming.write(envelope("response", wait.req_id, meta));
  await assert.rejects(pending, { code: "NOT_SUPPORTED" });
  await caller.close();
});

test("Provider 核对凭证与目标，并可并发取消正在等待的调用", { timeout: 2000 }, async () => {
  const endpoint = new TestEndpoint();
  const outgoing = endpoint.outgoing[Symbol.asyncIterator]();
  const schemes = [{ name: "counter", contract: "ghrah.counter/v1", actions: ["increment"] }];
  const provider = new Provider(endpoint, {
    enrollment: "valid",
    schemes,
    payloads: jsonPayloads,
    invoke(_context, _action, _value, signal) {
      return new Promise((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(signal.reason), { once: true });
      });
    },
  });
  const loop = provider.serve();
  async function exchange(id, meta) {
    endpoint.incoming.write(envelope("request", id, meta));
    const { value: reply } = await outgoing.next();
    assert.equal(reply.req_id, id);
    return reply;
  }
  assert.equal((await exchange(1, { op: "describe", enrollment: "other" })).error.code, "ACCESS_DENIED");
  assert.deepEqual((await exchange(2, { op: "describe", enrollment: "valid" })).meta, { schemes });
  assert.equal((await exchange(3, { op: "bind_schemes", schemes: { counter: "s" } })).meta.bound, true);
  assert.equal((await exchange(4, { op: "bind_schemes", schemes: { counter: "other" } })).error.code, "CONTRACT_MISMATCH");
  const target = { scheme_id: "s", provider_object_id: "counter" };
  const invocation = {
    ...target, op: "invoke", invocation_id: "i", action: "increment",
    context: { ...target, principal: "actual", session_id: "session", invocation_id: "i" },
  };
  assert.equal((await exchange(5, { ...invocation, context: { ...invocation.context, scheme_id: "other" } })).error.code, "INVALID_ARGUMENT");
  endpoint.incoming.write(envelope("request", 6, invocation, jsonPayloads.encode({})));
  endpoint.incoming.write(envelope("request", 7, { op: "cancel", scheme_id: "s", invocation_id: "i" }));
  const replies = new Map();
  for (let count = 0; count < 2; count++) {
    const { value: reply } = await outgoing.next();
    replies.set(reply.req_id, reply);
  }
  assert.equal(replies.get(6).error.code, "CANCELLED");
  assert.equal(replies.get(6).meta.reported_effect, "UNKNOWN");
  assert.equal(replies.get(7).meta.cancel_requested, true);
  const path = new URL("../../contracts/kernel/rpc-payload/v1/e1-vectors.json", import.meta.url);
  const ref = JSON.parse(readFileSync(path)).reference.envelope.meta.rpc_payload_ref;
  const rejected = await exchange(8, { ...invocation, rpc_payload_ref: ref });
  assert.equal(rejected.error.code, "NOT_SUPPORTED");
  assert.equal(rejected.meta.reported_effect, "NO_EFFECT");
  endpoint.incoming.end();
  await loop;
});
