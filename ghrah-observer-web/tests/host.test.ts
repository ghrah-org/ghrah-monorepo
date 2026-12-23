import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
import test from "node:test";
import { createHost } from "../src/host.ts";

const host = createHost({
  url: "/observer/events", subscribe: () => () => {}, connect: () => {}, disconnect: () => {},
});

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

const samples = JSON.parse(readFileSync(new URL("../../contracts/observer/gateway-errors.json", import.meta.url), "utf8"));
const file = new File(["demo"], "demo.txt");

class Upload {
  static last: Upload;
  upload = { onprogress: null as Function | null };
  onload?: Function;
  onerror?: Function;
  onabort?: Function;
  status = 0;
  responseText = "";
  open(_method: string, _url: string) {}
  send() { Upload.last = this; }
  abort() { this.onabort?.(); }
  reply(status: number, text: string) {
    this.status = status;
    this.responseText = text;
    this.onload?.();
  }
}

test("两种传输兼容新旧错误回执及非 JSON 故障，合法 null 和损坏正文分开", async (t) => {
  Object.assign(globalThis, { XMLHttpRequest: Upload });
  t.after(() => Reflect.deleteProperty(globalThis, "XMLHttpRequest"));
  let response: Response;
  const fetch = t.mock.method(globalThis, "fetch", async () => response);
  async function check(status: number, text: string, expected?: object) {
    response = new Response(text, { status });
    const request = host.request("/api/x");
    const upload = host.upload("/api/x", file);
    Upload.last.reply(status, text);
    for (const result of [request, upload]) {
      if (expected) await assert.rejects(result, { status, ...expected });
      else assert.equal(await result, null);
    }
  }
  for (const { status, body } of samples) {
    await check(status, JSON.stringify(body), {
      kind: "http", code: body.error, effect: body.effect, message: body.message ?? body.error,
      ...(body.stage ? { stage: body.stage } : {}),
    });
  }
  await check(404, '{"error":"ROUTE_UNAVAILABLE"}', { kind: "http", code: "ROUTE_UNAVAILABLE", effect: undefined });
  await check(502, "<html>", { kind: "http", message: "HTTP 502" });
  await check(200, "null");
  await check(200, "{", { kind: "decode" });
  assert.equal(fetch.mock.callCount(), samples.length + 4);
});

test("连接中断和上传进度都不能确认业务结果，取消后忽略迟到事件", async (t) => {
  Object.assign(globalThis, { XMLHttpRequest: Upload });
  t.after(() => Reflect.deleteProperty(globalThis, "XMLHttpRequest"));
  t.mock.method(globalThis, "fetch", async () => { throw new TypeError("offline"); });
  await assert.rejects(host.request("/api/x"), { kind: "transport" });
  const progress: number[] = [];
  const options = { onProgress: (n: number) => progress.push(n) };
  const lost = host.upload("/api/x", file, options);
  const xhr = Upload.last;
  xhr.upload.onprogress?.({ lengthComputable: true, loaded: 1, total: 1 });
  xhr.onerror?.();
  await assert.rejects(lost, { kind: "transport" });
  for (const reason of [undefined, "stop", new Error("cancel")]) {
    const c = new AbortController();
    const task = host.upload("/api/x", file, { ...options, signal: c.signal });
    const current = Upload.last;
    c.abort(reason);
    await assert.rejects(task, e => reason === undefined
      ? e instanceof DOMException && e.name === "AbortError" && Reflect.get(e, "kind") === "aborted"
      : e === reason);
    current.reply(200, "null");
    current.upload.onprogress?.({ lengthComputable: true, loaded: 1, total: 1 });
    await assert.rejects(host.request("/api/x", "POST", { signal: c.signal }), e => e === c.signal.reason);
  }
  assert.deepEqual(progress, [1]);
});

test("非业务地址、跨源和歧义路径在传输前拒绝，不回显查询令牌", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({}));
  let uploads = 0;
  Object.assign(globalThis, { XMLHttpRequest: class { constructor() { uploads++; } } });
  t.after(() => Reflect.deleteProperty(globalThis, "XMLHttpRequest"));
  for (const path of ["https://elsewhere.invalid/api/a", "//host/api/a", "/observer/directory",
    "data:text/plain,hello", "/api", "/api/a/", "/api//a", "/api/a/../b", "/api/./x",
    "/api/%2e/x", "/api/a%2fb", "/api/a\\b", "/api/a#x", "/api/x?upload_token=private",
    "/api/x?upload_token=" + "0".repeat(32) + "&upload_token=private", "/api/x?other=1"]) {
    for (const call of [host.request(path), host.upload(path, file)]) {
      await assert.rejects(call, (error: Error & { kind?: string; effect?: string }) =>
        error.kind === "validation" && error.effect === "NOT_DISPATCHED" && !error.message.includes("private"));
    }
  }
  await assert.rejects(host.request("/api/test", "GET", { body: {} }), { kind: "validation" });
  await assert.rejects(host.request("/api/test", "PUT" as "POST"), { kind: "validation" });
  assert.equal(fetch.mock.callCount(), 0);
  assert.equal(uploads, 0);
});

test("同源跨构件调用与上传查询原样交付，调用来源不取自页面 base", async t => {
  const origin = "https://observer.test";
  const path = "/api/subject/agent-templates/create";
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({}));
  let uploadUrl = "";
  Object.assign(globalThis, { location: { origin }, XMLHttpRequest: class extends Upload {
    open(_method: string, url: string) { uploadUrl = url; }
  } });
  t.after(() => {
    Reflect.deleteProperty(globalThis, "location");
    Reflect.deleteProperty(globalThis, "XMLHttpRequest");
  });
  await host.request(path, "POST");
  await host.request(origin + path, "POST");
  assert.deepEqual(fetch.mock.calls.map(c => c.arguments[0]), [origin + path, origin + path]);
  await assert.rejects(host.request(origin + ".invalid/api/test"), { kind: "validation" });
  const tokenPath = "/api/project-room/attachment-upload?upload_token=" + "f".repeat(32);
  const result = host.upload(tokenPath, file);
  assert.equal(uploadUrl, origin + tokenPath);
  Upload.last.reply(200, "null");
  await result;
});
