import { textFiles } from "../src/desktop/files.ts";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { directoryStream } from "../src/page/stream.ts";
import type { Directory } from "../src/directory.ts";
import { viewHost } from "../src/view-host.ts";
import { connection } from "../src/connection.ts";

const sample = JSON.parse(readFileSync(new URL("../../contracts/observer/directory-v1.json", import.meta.url), "utf8"));
const legacy = { schema: 1, nodes: [] };

function fixture() {
  const sources: EventSource[] = [];
  const commits: Directory[] = [];
  const states: string[] = [];
  const stream = directoryStream("https://local/observer/events", next => {
    commits.push(next);
    states.push("commit");
  }, status => states.push(status), url => {
    const source = { url, close() {} } as EventSource;
    sources.push(source);
    return source;
  });
  stream.connect();
  function emit(data: unknown, source = sources.at(-1)!) {
    source.onmessage!(new MessageEvent("message", { data: JSON.stringify(data) }));
    return states.at(-1);
  }
  return { ...stream, emit, sources, states, commits };
}

test("重连前后都只接受完整发布目录，旧事件无效", () => {
  const stream = fixture();
  stream.connect();
  assert.equal(stream.sources.length, 1);
  const old = stream.sources[0]!;
  assert.equal(old.url, "https://local/observer/events");
  assert.equal(stream.emit({ ...sample, schema: 2 }), "invalid");
  assert.equal(stream.emit(sample), "connected");
  assert.equal(stream.emit(legacy), "invalid");
  stream.close();
  stream.connect();
  stream.emit(sample, old);
  old.onerror?.(new Event("error"));
  assert.equal(stream.emit(legacy), "invalid");
  assert.equal(stream.emit({ ...sample, revision: 6 }), "invalid");
  assert.equal(stream.emit(sample), "connected");
  assert.deepEqual(stream.states, ["connecting", "invalid", "commit", "connected", "invalid",
    "connecting", "invalid", "invalid", "commit", "connected"]);
});

test("修订只在同一进程内比较，等修订不可换内容，损坏数据不占用修订", () => {
  const { emit, commits } = fixture();
  assert.equal(emit(sample), "connected");
  assert.equal(emit({ ...sample, revision: 6 }), "invalid");
  assert.equal(emit({ ...sample, nodes: [] }), "invalid");
  assert.equal(emit({ ...sample, revision: 8, nodes: [{ ...sample.nodes[0], owner: "other" }] }), "invalid");
  assert.equal(emit(sample), "connected");
  const parent = { ...sample.nodes[0], owner: "new", publication: "9".repeat(32) };
  const child = { ...sample.nodes[1], parent: { id: parent.id, owner: parent.owner } };
  assert.equal(emit({ ...sample, revision: 8, nodes: [child, parent] }), "connected");
  assert.equal(emit({ ...sample, epoch: "b".repeat(32), revision: 0, nodes: [] }), "connected");
  assert.equal(emit({ ...sample, revision: 9 }), "invalid");
  assert.equal(commits.length, 4);
});

test("挂载撤回在下一次连接通知前解除接收端、订阅和可取消请求", () => {
  const { api, report } = connection("url", () => {}, () => {});
  let signal: AbortSignal | undefined;
  let released = 0;
  const view = viewHost({
    connection: api, contentId: "id", get borrowed() { return true; },
    offer: () => () => { released++; },
    async request(_path, _method, options) { signal = options?.signal; },
    async upload() {},
  });
  const seen: string[] = [];
  const unsubscribe = view.host.connection.subscribe(state => seen.push(state));
  const withdraw = view.host.offer!({ title: "t", appendQuote: () => true });
  void view.host.request("/api/test", "GET", { signal: new AbortController().signal });
  assert.equal(view.host.borrowed, true);
  assert.equal(view.host.contentId, "id");
  view.dispose();
  assert.equal(signal?.aborted, true);
  assert.equal(released, 1);
  report("connected");
  unsubscribe();
  withdraw();
  assert.deepEqual(seen, ["connecting"]);
  assert.equal(released, 1);
});

test("文件、标签标题与引用只交给根挂载，撤回令旧回调失效", () => {
  const { api } = connection("url", () => {}, () => {});
  const labels: (string | undefined)[] = [];
  const received: string[] = [];
  const base = {
    connection: api, hosting: true, async request() {}, async upload() {},
    openFiles: (signal: AbortSignal) => textFiles({} as Window, signal),
    setTabLabel: (name?: string) => labels.push(name),
    quote: (text: string) => !!received.push(text),
  };
  const root = viewHost(base);
  const child = viewHost(base, false);
  assert.equal(root.host.files?.mode, "download");
  assert.equal(child.host.files, undefined);
  assert.equal(child.host.setTabLabel, undefined);
  assert.equal(child.host.quote, undefined);
  assert.equal(child.host.hosting, false);
  const send = root.host.quote!;
  const label = root.host.setTabLabel!;
  label("示例");
  assert.ok(send("选区"));
  root.dispose();
  label("旧标题");
  assert.equal(send("迟到"), false);
  assert.deepEqual(labels, ["示例", undefined]);
  assert.deepEqual(received, ["选区"]);
});
