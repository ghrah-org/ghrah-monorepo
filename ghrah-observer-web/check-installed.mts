// SPDX-License-Identifier: Apache-2.0
// 从可信的临时安装代启动服务，比较交付回执、实际文件与同源 HTTP 响应。
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtemp, readFile, realpath, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { chromium, expect } from "@playwright/test";

const [, , installed, receipt] = process.argv;
if (!installed || !receipt) throw new Error("需要临时安装代目录与两包 receipt.json");
const root = await realpath(installed);
const plan = join(root, "runtime-plan.json");
const { id, assembly } = JSON.parse(await readFile(plan, "utf8"));
assert.ok(id === "ghrah" || id === "observer-minimal");
const empty = id === "observer-minimal";
const installedEditor = assembly.lock.members.some((m: { id: string }) => m.id === "text-editor");
const { packages } = JSON.parse(await readFile(receipt, "utf8"));
const digest = (bytes: Buffer) => createHash("sha256").update(bytes).digest("hex");
const resources = new Map<string, string>();
for (const name of ["ghrah-observer", "ghrah-observer-backend"]) {
  const member = assembly.lock.members.find((item: { id: string }) => item.id === name);
  assert.equal(member.sha256, packages[name].sha256, name);
  for (const { path, sha256 } of packages[name].files) {
    assert.equal(digest(await readFile(join(root, "packages", name, path))), sha256, path);
    resources.set(path, sha256);
  }
}

async function check(url: string) {
  assert.equal(new URL(url).hostname, "127.0.0.1");
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const errors: string[] = [];
    page.on("pageerror", error => errors.push(error.message));
    for (const [path, asset] of Object.entries({
      "/": "shell/index.html", "/desktop": "shell/index.html",
      "/shell/app.js": "shell/app.js", "/shell/vue.js": "shell/vue.js",
      "/shell/style.css": "shell/style.css", "/shell/theme.css": "theme/theme.css",
    })) {
      const response = await page.request.get(url + path);
      assert.equal(response.status(), 200, path);
      assert.equal(digest(await response.body()), resources.get("web/" + asset), path);
    }
    const directory = await page.request.get(url + "/observer/directory?schema=1");
    const { nodes } = await directory.json();
    assert.ok(!nodes.some((n: { component: string }) => n.component === "text-editor"));
    if (empty) assert.deepEqual(nodes, []);
    else assert.ok(nodes.some((n: { component: string }) => n.component === "subject"));
    await page.goto(url + "/desktop");
    const dock = page.getByRole("navigation", { name: "Dock" });
    const button = (name: string) => dock.getByRole("button", { name, exact: true });
    await button("桌面设置").click({ timeout: 10000 });
    const settings = page.locator('.obs-window[aria-label="桌面设置"]');
    await expect(settings).toBeVisible();
    await expect(settings.locator(".obs-tabs")).toHaveCount(0);
    await expect(button("文本编辑器")).toHaveCount(installedEditor ? 1 : 0);
    if (!empty) await expect(button("Subject")).toBeEnabled();
    if (installedEditor) {
      await page.evaluate(() => {
        Object.assign(window, { showOpenFilePicker: undefined, showSaveFilePicker: undefined });
      });
      await button("文本编辑器").click();
      const editor = page.locator(".obs-editor");
      const text = editor.getByRole("textbox");
      await editor.locator("input").setInputFiles({
        name: "原稿.txt", mimeType: "text/plain", buffer: Buffer.from("原始内容"),
      });
      await expect(text).toHaveValue("原始内容");
      await text.fill("存档内容");
      const saved = page.waitForEvent("download", { timeout: 10000 });
      await editor.getByRole("button", { name: "下载副本" }).click();
      assert.equal(await readFile(await (await saved).path(), "utf8"), "存档内容");
    }
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ id, nodes: nodes.length, files: resources.size, editor: installedEditor }));
  } finally {
    await browser.close();
  }
}

const work = await mkdtemp(join(tmpdir(), "obs-"));
const manager = spawn(join(root, "env/.venv/bin/python"), [
  "-I", "-B", "-m", "ghrah_service_manager", "--runtime-plan", plan,
  "--instance-root", work, "--data-root", join(work, "data"),
], {
  cwd: work, stdio: ["ignore", "pipe", "inherit"],
  env: { ...process.env, HOME: work, XDG_CONFIG_HOME: work, XDG_DATA_HOME: work, GHRAH_HOME: work },
});
const closed = new Promise(resolve => {
  manager.once("error", resolve);
  manager.once("close", resolve);
});
const timeout = setTimeout(() => manager.kill("SIGTERM"), 120000);
try {
  const events: string[] = [];
  for await (const line of createInterface({ input: manager.stdout })) {
    const event = JSON.parse(line);
    events.push(event.event);
    if (event.event === "failed") throw new Error(event.error);
    if (event.event === "ready") {
      await check(event.services.observer.details.observer_url);
      manager.kill("SIGTERM");
    }
    if (event.event === "stopped") {
      assert.equal(event.kernel_exit_code, 0);
      assert.equal(event.service_count, 0);
    }
  }
  assert.equal(await closed, 0);
  assert.deepEqual(events, ["ready", "stopped"]);
} finally {
  clearTimeout(timeout);
  if (manager.exitCode === null && !manager.killed) manager.kill("SIGTERM");
  await closed;
  await rm(work, { recursive: true, force: true });
}
