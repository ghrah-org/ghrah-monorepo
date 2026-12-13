import { expect, test } from "@playwright/test";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { root, start, writeAgentconfManifest } from "./observer-runtime.ts";

test("Core 的宿主开关和指定版本副作用许可独立生效", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-host-"));
  let runtime;
  try {
    const manifest = await writeAgentconfManifest(directory, join(directory, "agentconf.db"));
    await writeFile(join(directory, "metrics.toml"), `
schema = 1
id = "metrics"
version = "1.1.0"
[build]
[providers.metrics]
exec = { program = ${JSON.stringify(join(root, ".venv/bin/python"))}, args = [${JSON.stringify(join(root, "ghrah-service-manager/tests/metrics_host_fixture.py"))}] }
provider = "executor"
kind = "executor"
requires_ready = ["names"]
[providers.metrics.schemes.metrics]
contract = "demo.metrics/v1"
actions = ["execute", "plan"]
[providers.metrics.schemes.lifecycle]
contract = "ghrah.service-lifecycle/v1"
actions = ["publish_executor"]
[providers.metrics.bindings.metrics]
path = "/scheme/lab/metrics"
scheme = "metrics"
scope = "system"
namespace = "system"
`);
    await writeFile(manifest, (await readFile(manifest, "utf8"))
      .replace("services = [", 'services = ["metrics",')
      .replace("components = [", 'components = ["metrics.toml",') + `
[settings.core-abilities.executors.metrics]
path = "/scheme/lab/metrics"
contract = "demo.metrics/v1"
delegation = { packages = ["lab.metrics"] }
[settings.metrics]
executor_target = "core-abilities"
records_db = ${JSON.stringify(join(directory, "records.db"))}
[[access]]
subject = "metrics"
resource = "core-abilities"
actions = ["declare_ability", "register_executor"]
[[access]]
subject = "core-abilities"
resource = "metrics"
actions = ["execute", "plan"]
`);
    runtime = await start(manifest, join(directory, "control.sock"));
    const url = runtime.url;
    const available = async (member: string) => {
      const response = await request.post(url + "/api/core/ability/catalog-member", {
        data: { ref: { package: "lab.metrics", version: "1.1.0", member } },
      });
      return (await response.json()).executable;
    };
    await page.goto(url);
    await page.locator(".project-profile .instance-menu-trigger").click();
    await page.getByRole("menuitem", { name: "能力管理", exact: true }).click();
    const panel = page.getByRole("region", { name: "能力管理", exact: true });
    const host = panel.locator(".ability-section").filter({ hasText: "demo.metrics/v1" });
    await expect(panel.getByText("CoreHost", { exact: true })).toBeVisible();
    await expect(host.getByText("受托服务")).toBeVisible();
    await host.getByRole("button", { name: /lab\.metrics/ }).click();
    await expect(host.getByText("notes:write", { exact: true })).toBeVisible();
    expect(await available("measure")).toBe(true);
    expect(await available("save")).toBe(false);
    await host.getByRole("button", { name: "启用本版本副作用" }).click();
    await expect.poll(() => available("save")).toBe(true);
    await host.getByRole("button", { name: "停用宿主" }).click();
    await expect.poll(() => available("measure")).toBe(false);
    expect(await available("save")).toBe(false);
    await page.setViewportSize({ width: 390, height: 610 });
    await host.getByRole("button", { name: "启用宿主" }).click();
    await expect.poll(() => available("save")).toBe(true);
    await host.getByRole("button", { name: "关闭本版本副作用" }).click();
    await expect.poll(() => available("save")).toBe(false);
    expect(await available("measure")).toBe(true);
    expect(await panel.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
