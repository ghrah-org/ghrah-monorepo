import assert from "node:assert/strict";
import test from "node:test";
import { localFiles, plainText, serializeText, textFiles } from "../src/desktop/files.ts";

test("编辑保留 UTF-8 BOM 和原换行，未修改时混合换行也逐字保留", () => {
  const raw = "\uFEFF第一行\r\n第二行\n";
  assert.equal(plainText(raw), "第一行\n第二行\n");
  assert.equal(serializeText(raw, plainText(raw)), raw);
  assert.equal(serializeText(raw, "第三行\n"), "\uFEFF第三行\r\n");
  assert.equal(serializeText("", "正文\n"), "正文\n");
});

test("Tauri 打开、保存和释放只传递本页文档令牌，另存与取消不重用原件", async () => {
  const calls: unknown[] = [];
  const files = localFiles({
    __GHRAH_EDITOR__: true,
    __TAURI_INTERNALS__: {
      async invoke(command: string, args?: Record<string, unknown>) {
        calls.push([command, args]);
        if (command === "editor_open") return { token: "first", name: "示例.txt", text: "旧" };
        if (args?.token === "first") return { token: "second", name: "示例.txt" };
        return null;
      },
    },
  } as unknown as Window);
  const original = await files.open();
  assert.equal(original?.raw, "旧");
  const next = await files.save(original, "新", false);
  assert.equal(next?.raw, "新");
  assert.equal(await files.save(next, "另存", true), undefined);
  files.release(next);
  assert.deepEqual(calls, [
    ["editor_open", undefined],
    ["editor_save", { token: "first", text: "新" }],
    ["editor_save", { token: null, text: "另存" }],
    ["editor_release", { token: "second" }],
  ]);
});

test("浏览器拒绝超大文件和含空字节的内容，写入失败时中止文件流", async () => {
  const files = localFiles({} as Window);
  await assert.rejects(files.open(new File(["坏\0文件"], "demo")), error => error === "invalid");
  await assert.rejects(files.open(new File([new Uint8Array(8388609)], "large")), error => error === "large");
  let aborted = false;
  const handle = {
    getFile: async () => new File(["旧"], "demo"),
    createWritable: async () => ({
      write: async () => { throw new Error("disk full"); },
      abort: async () => { aborted = true; },
    }),
  } as unknown as FileSystemFileHandle;
  await assert.rejects(files.save({ name: "demo", raw: "旧", handle }, "新", false), /disk full/);
  assert.ok(aborted);
});

test("文件授权不暴露令牌，不接受跨标签、复制或已释放的文档", async () => {
  const calls: string[] = [];
  const win = {
    __GHRAH_EDITOR__: true,
    __TAURI_INTERNALS__: { async invoke(command: string) {
      calls.push(command);
      if (command === "editor_open") return { name: "a", token: "secret", text: "正文" };
    } },
  } as unknown as Window;
  const lifetime = new AbortController();
  const files = textFiles(win, lifetime.signal);
  const other = textFiles(win, new AbortController().signal);
  assert.equal(files.mode, "native");
  const doc = (await files.open())!;
  assert.deepEqual(doc, { name: "a", raw: "正文", writable: true });
  assert.ok(Object.isFrozen(doc));
  await assert.rejects(other.save(doc, "x", false), { name: "NotAllowedError" });
  await assert.rejects(files.save({ ...doc }, "x", false), { name: "NotAllowedError" });
  files.release(doc);
  await assert.rejects(files.save(doc, "x", false), { name: "NotAllowedError" });
  await files.open();
  lifetime.abort();
  await assert.rejects(files.open(), { name: "AbortError" });
  assert.deepEqual(calls, ["editor_open", "editor_release", "editor_open", "editor_release"]);
});

test("撤回后迟到的打开结果立即释放，缺失原生桥时只提供实际可用的文件方式", async () => {
  const pending = Promise.withResolvers<unknown>();
  let released = 0;
  const win = { __GHRAH_EDITOR__: true, __TAURI_INTERNALS__: {
    async invoke(command: string) {
      if (command === "editor_open") return pending.promise;
      if (command === "editor_release") released++;
    },
  } } as unknown as Window;
  const life = new AbortController();
  const open = textFiles(win, life.signal).open();
  life.abort();
  pending.resolve({ token: "a", name: "a", text: "a" });
  await assert.rejects(open, { name: "AbortError" });
  assert.equal(released, 1);
  const signal = new AbortController().signal;
  const download = textFiles({ __GHRAH_EDITOR__: true } as unknown as Window, signal);
  assert.ok(download.inputOnly && download.copyOnly && download.mode === "download");
  const browser = textFiles({ showSaveFilePicker() {} } as unknown as Window, signal);
  assert.ok(browser.inputOnly && !browser.copyOnly && browser.mode === "browser");
});
