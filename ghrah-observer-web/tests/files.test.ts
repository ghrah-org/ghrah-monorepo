import assert from "node:assert/strict";
import test from "node:test";
import { localFiles, plainText, serializeText } from "../src/desktop/files.ts";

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
