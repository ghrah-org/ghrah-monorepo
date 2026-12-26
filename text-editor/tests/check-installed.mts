// SPDX-License-Identifier: Apache-2.0
/** 用已安装实例的解释器启动 Observer。只在新建的临时目录和浏览器临时存储中写文件。 */
import { chromium, expect, type Page } from "@playwright/test";
import assert from "node:assert/strict";
import { randomUUID, createHash } from "node:crypto";
import { spawn } from "node:child_process";
import { mkdtemp, readFile, realpath, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";

const root = await realpath(process.argv[2]!);
const plan = join(root, "runtime-plan.json");
const { assembly } = JSON.parse(await readFile(plan, "utf8"));
const member = assembly.lock.members.find((m: { id: string }) => m.id === "text-editor");
const windows = process.platform === "win32";
const work = await mkdtemp(join(tmpdir(), "editor-"));
const original = "\uFEFF一行\r\n二行";
const edited = "\uFEFF修改\r\n二行";
const filename = "九夏笔记.txt";
const other = "备份副本.txt";

async function postpone(page: Page) {
  const canceled = page.waitForEvent("dialog", { timeout: 6000 }).then(async dialog => {
    assert.equal(dialog.type(), "beforeunload");
    await dialog.dismiss();
  });
  await page.evaluate(() => { setTimeout(() => location.reload(), 0); });
  await canceled;
  assert.ok(!page.isClosed());
}

async function check(url: string) {
  assert.equal(new URL(url).hostname, "127.0.0.1");
  const browser = await chromium.launch(windows ? { channel: "msedge" } : {});
  try {
    for (const mode of ["browser", "native-adapter"] as const) {
      const page = await browser.newPage();
      page.setDefaultTimeout(12000);
      const errors: string[] = [];
      const modules: string[] = [];
      const frames: string[] = [];
      page.on("pageerror", e => errors.push(e.message));
      page.on("websocket", socket => socket.on("framesent", f => frames.push(String(f.payload))));
      page.on("request", request => {
        if (request.url().includes("/components/text-editor/")) modules.push(request.url());
      });
      await page.goto(url + "/desktop");
      const dock = page.getByRole("navigation", { name: "Dock" });
      await expect(dock.getByRole("button", { name: "Subject", exact: true })).toBeEnabled();
      const launch = dock.getByRole("button", { name: "文本编辑器", exact: true });
      await expect(launch).toHaveCount(member ? 1 : 0);
      assert.deepEqual(modules, []);
      if (!member) break;
      const source = join(work, filename);
      const target = join(work, other);
      let expire = false;
      const pending = Promise.withResolvers<void>();
      if (mode === "browser") {
        await page.evaluate(async ({ filename, other, original }) => {
          const dir = await navigator.storage.getDirectory();
          const file = await dir.getFileHandle(filename, { create: true });
          const stream = await file.createWritable();
          await stream.write(original);
          await stream.close();
          Object.assign(window, {
            showOpenFilePicker: async () => [file],
            showSaveFilePicker: () => dir.getFileHandle(other, { create: true }),
          });
        }, { filename, other, original });
      } else {
        // 用固定的两个临时文件替代原生对话框。浏览器只能获得名称和一次性授权。
        await writeFile(source, original);
        const grants = new Map<string, string>();
        await page.exposeFunction("invokeFile", async (command: string, input?: { token: string | null; text: string }) => {
          if (command === "editor_release") { grants.delete(input!.token!); return; }
          const token = randomUUID();
          if (command === "editor_open") {
            grants.set(token, source);
            return { token, name: filename, text: await readFile(source, "utf8") };
          }
          assert.equal(command, "editor_save");
          const path = input!.token === null ? target : grants.get(input!.token);
          if (!path || (expire && input!.token)) return "expired";
          await pending.promise;
          await writeFile(path, input!.text);
          grants.set(token, path);
          return { token, name: path === target ? other : filename };
        });
        await page.evaluate(() => Object.assign(window, {
          __GHRAH_EDITOR__: true,
          __TAURI_INTERNALS__: { async invoke(...args: unknown[]) {
            const result = await (window as any).invokeFile(...args);
            if (result === "expired") throw result;
            return result;
          } },
        }) && true);
      }
      await launch.click();
      const editor = page.locator(".obs-editor");
      const button = (name: string) => editor.getByRole("button", { name, exact: true });
      const text = editor.getByRole("textbox");
      const status = editor.getByRole("status");
      await button("打开文件").click();
      await expect(text).toHaveValue("一行\n二行");
      const format = editor.locator(".obs-editor-format");
      if (member.revision === 2) await expect(format).toHaveText("UTF-8 BOM · CRLF");
      if (member.revision === 1) await expect(format).toHaveCount(0);
      assert.equal(modules.length, 1);
      const script = await readFile(join(root, "packages/text-editor/web/text-editor/editor.js"));
      const digest = createHash("sha256").update(script).digest("hex");
      assert.ok(modules[0]!.includes(digest));
      if (mode === "native-adapter") {
        await button("保存").click();
        await expect(status).toHaveText("正在保存…");
        await postpone(page);
        pending.resolve();
        await expect(status).toHaveText("已保存");
      }
      await text.fill("修改\n二行");
      await postpone(page);
      await expect(text).toHaveValue("修改\n二行");
      const bytes = async (name: string) => mode === "native-adapter" ? readFile(join(work, name))
        : Buffer.from(await page.evaluate(async name => {
          const handle = await (await navigator.storage.getDirectory()).getFileHandle(name);
          return [...new Uint8Array(await (await handle.getFile()).arrayBuffer())];
        }, name));
      await button("保存").click();
      await expect(status).toHaveText("已保存");
      assert.deepEqual(await bytes(filename), Buffer.from(edited));
      if (mode === "browser") {
        await page.evaluate(async name => {
          const handle = await (await navigator.storage.getDirectory()).getFileHandle(name);
          const stream = await handle.createWritable();
          await stream.write("外部修改");
          await stream.close();
        }, filename);
      } else expire = true;
      await text.fill("私有正文\n二行");
      await button("保存").click();
      await expect(status).toContainText(mode === "browser" ? "外部更改" : "保存失败");
      await expect(text).toHaveValue("私有正文\n二行");
      await button("另存为").click();
      await expect(status).toHaveText("已保存");
      assert.deepEqual(await bytes(other), Buffer.from("\uFEFF私有正文\r\n二行"));
      assert.deepEqual(await bytes(filename), Buffer.from(mode === "browser" ? "外部修改" : edited));
      assert.ok(!frames.some(f => [filename, other, "私有正文", work].some(s => f.includes(s))));
      assert.deepEqual(errors, []);
      await page.close();
      console.log(JSON.stringify({ mode, platform: process.platform, revision: member.revision, digest }));
    }
  } finally {
    await browser.close();
  }
}

const manager = spawn(join(root, "env/.venv", windows ? "Scripts/python.exe" : "bin/python"), [
  "-I", "-B", "-m", "ghrah_service_manager", "--runtime-plan", plan,
  ...(windows ? ["--watch-stdin"] : []),
  "--instance-root", work, "--data-root", join(work, "data"),
], {
  cwd: work, stdio: ["pipe", "pipe", "inherit"],
  env: { ...process.env, HOME: work, USERPROFILE: work, XDG_CONFIG_HOME: work, XDG_DATA_HOME: work, GHRAH_HOME: work },
});
const closed = new Promise(resolve => {
  manager.once("error", resolve);
  manager.once("close", resolve);
});
const timer = setTimeout(() => manager.kill(), 120000);
try {
  let ready = false;
  for await (const line of createInterface({ input: manager.stdout })) {
    const event = JSON.parse(line);
    if (event.event === "failed") throw new Error(event.error);
    if (event.event === "ready") {
      await check(event.services.observer.details.observer_url);
      ready = true;
      if (windows) manager.stdin.end();
      else manager.kill();
    }
  }
  assert.ok(ready);
  assert.equal(await closed, 0);
} finally {
  clearTimeout(timer);
  if (manager.exitCode === null && !manager.killed) {
    if (windows) manager.stdin.end();
    else manager.kill();
  }
  await closed;
  await rm(work, { recursive: true, force: true });
}
