import { expect, test } from "@playwright/test";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { root, start } from "./observer-runtime.ts";

for (const minimumHost of [1, 2]) {
  test(`桌面按实际登记加载应用，撤回后清理授权，最低宿主版本 ${minimumHost}`, async ({ page, request }) => {
    const directory = await mkdtemp(join(tmpdir(), "obs-app-"));
    const manifest = join(directory, "test.toml");
    const components = ["ghrah-kernel", "ghrah-observer-backend", "ghrah-observer-web",
      "ghrah-observer-web/e2e/fixtures/probe"].map(dir => join(root, dir, "component.toml"));
    await writeFile(join(directory, "probe.js"), `
      export default {
        props: ["host"],
        setup({host}) {
          host.setTabLabel("工作副本");
          window.oldFiles = host.files;
          return () => host.files.mode + "/" + typeof host.offer + "/" + typeof host.quote;
        }
      };
    `);
    await writeFile(manifest, `
schema = 1
version = "test-app"
services = ["names", "observer"]
components = ${JSON.stringify(components)}

[settings.observer]
web_root = ${JSON.stringify(join(root, "ghrah-observer-web/dist"))}
desktop_tabs = ["probe"]
desktop_files = ["probe"]
asset_roots = { probe = ${JSON.stringify(directory)} }

[settings.observer.desktop_applications.probe]
title = "校对工具"
minimumHost = ${minimumHost}
required = ["tabs", "textFiles"]
optional = ["offer", "quote", "future"]

[[access]]
subject = "probe"
resource = "observer"
actions = ["register"]

[[access]]
subject = "observer"
resource = "probe"
actions = ["read"]
`);
    const runtime = await start(manifest, join(directory, "ctl.sock"));
    try {
      await page.addInitScript(() => {
        Object.assign(window, { showOpenFilePicker: undefined, showSaveFilePicker: undefined });
      });
      const modules: string[] = [];
      page.on("request", r => { if (r.url().includes("/components/probe/")) modules.push(r.url()); });
      const snapshots: { catalog: number; applications: { entry: string }[] }[] = [];
      page.on("websocket", socket => socket.on("framereceived", frame =>
        snapshots.push(JSON.parse(String(frame.payload)))));
      await page.goto(runtime.url + "/desktop");
      const dock = page.getByRole("navigation", { name: "Dock" });
      const item = dock.getByRole("button", { name: "校对工具" });
      await expect.poll(() => snapshots.length).toBeGreaterThan(0);
      await expect(item).toHaveCount(0);
      await expect(dock.getByRole("button", { name: "文本编辑器" })).toHaveCount(0);
      await runtime.control("start", "probe");
      await expect.poll(() => snapshots.at(-1)?.catalog).toBeGreaterThan(0);
      const directory = await (await request.get(runtime.url + "/observer/directory")).json();
      expect(directory.nodes).toEqual([]);
      expect(modules).toEqual([]);
      if (minimumHost > 1) {
        expect(snapshots.at(-1)!.applications).toEqual([]);
        await expect(item).toHaveCount(0);
        expect((await request.get(runtime.url + "/components/probe/probe.js")).status()).toBe(404);
        return;
      }
      await item.click();
      await expect(page.getByText("download/undefined/undefined")).toBeVisible();
      await expect(page.locator(".obs-tabs > div button")).toHaveText(["工作副本"]);
      expect(modules).toHaveLength(1);
      const prior = snapshots.at(-1)!.applications[0]!.entry;
      await runtime.control("stop", "probe");
      await expect(item).toHaveCount(0);
      await expect(page.locator(".obs-window")).toHaveCount(0);
      expect(await page.evaluate(async () => {
        const files = (window as Window & { oldFiles: { open(): Promise<unknown> } }).oldFiles;
        return files.open().then(() => "opened", error => error.name);
      })).toBe("AbortError");
      await runtime.control("start", "probe");
      await expect(item).toBeEnabled();
      expect(snapshots.at(-1)!.applications[0]!.entry).not.toBe(prior);
      await expect(page.locator(".obs-window")).toHaveCount(0);
    } finally {
      await runtime.stop();
      await rm(directory, { recursive: true, force: true });
    }
  });
}
