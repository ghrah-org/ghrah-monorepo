import assert from "node:assert/strict";
import { PassThrough } from "node:stream";
import test from "node:test";
import { Caller, jsonPayloads, Provider } from "../src/index.mjs";
import { envelope } from "../src/wire.mjs";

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
  endpoint.incoming.end();
  await loop;
});
