import assert from "node:assert/strict";
import test from "node:test";
import { host } from "../src/host.ts";

test("宿主发送 JSON 并保留服务返回的错误和效果证据", async (t) => {
  const controller = new AbortController();
  const fetch = t.mock.method(globalThis, "fetch", async () =>
    Response.json({ error: "IDEMPOTENCY_CONFLICT", effect: "PROVIDER_REPORTED_NO_EFFECT" }, { status: 409 }),
  );
  await assert.rejects(host.request("/api/room/chat", "POST", {
    body: { text: "消息" }, signal: controller.signal,
  }), {
    code: "IDEMPOTENCY_CONFLICT", effect: "PROVIDER_REPORTED_NO_EFFECT",
  });
  assert.deepEqual(fetch.mock.calls[0]?.arguments, [
    "/api/room/chat",
    {
      method: "POST", signal: controller.signal, cache: "no-store",
      headers: { "Content-Type": "application/json" }, body: '{"text":"消息"}',
    },
  ]);
});
