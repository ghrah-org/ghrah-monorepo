import { expect, test } from "@playwright/test";
import { execFile, spawn } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const workspace = fileURLToPath(new URL("../../", import.meta.url));
const probe = fileURLToPath(new URL("fixtures/probe/", import.meta.url));
const bin = join(workspace, ".venv", "bin");
const execute = promisify(execFile);

test("真实 Node Provider 可登记、调用并撤回构件", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-observer-test-"));
  const manifest = join(directory, "observer.toml");
  const socket = join(directory, "control.sock");
  const components = [
    join(workspace, "ghrah-kernel/component.toml"),
    join(workspace, "ghrah-observer-backend/component.toml"),
    join(workspace, "ghrah-observer-web/component.toml"),
    join(probe, "component.toml"),
  ];
  const callerMode = process.platform === "linux"
    ? '\n[python_caller_ipc]\nnames = "nonblocking"\nobserver = "nonblocking"\n'
    : "";

  await writeFile(manifest, `
schema = 1
version = "test-observer"
services = ["names", "observer"]
components = ${JSON.stringify(components)}

[settings.observer]
web_root = ${JSON.stringify(join(workspace, "ghrah-observer-web/dist"))}

[settings.observer.asset_roots]
probe = ${JSON.stringify(probe)}

[[access]]
subject = "probe"
resource = "observer"
actions = ["register"]

[[access]]
subject = "observer"
resource = "probe"
actions = ["read"]
${callerMode}
`);

  const runtime = spawn(join(bin, "python"), [join(workspace, "ghrah-service-manager/tests/fixture_runtime.py"), "--fixture", manifest, "--control-socket", socket], {
    cwd: directory,
    stdio: ["ignore", "pipe", "pipe"],
  });
  let ready;
  let stderr = "";
  runtime.stderr.setEncoding("utf8").on("data", (chunk) => { stderr += chunk; });
  createInterface({ input: runtime.stdout }).on("line", (line) => {
    const event = JSON.parse(line);
    if (event.event === "ready") ready = event;
  });
  const closed = new Promise((resolve) => {
    runtime.once("error", resolve);
    runtime.once("close", resolve);
  });
  const control = async (action: string) => {
    const { stdout } = await execute(join(bin, "ghrah-servicectl"), ["--socket", socket, action, "probe"]);
    return JSON.parse(stdout).result;
  };

  try {
    await expect.poll(() => ready, { message: "初始服务图应就绪" }).toBeDefined();
    const url = ready.services.observer.details.observer_url;
    await page.goto(url);
    const theme = await request.get(`${url}/shell/theme.css`);
    await expect(theme).toBeOK();
    expect(await theme.text()).toBe("");
    await expect(page.locator("main > *")).toHaveCount(0);
    await expect(page.locator("footer")).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "Observer" })).toHaveCount(0);
    const opened = await control("start");
    expect(opened).toMatchObject({ phase: "ready" });
    const command = (await readFile(`/proc/${opened.pid}/cmdline`, "utf8")).split("\0").slice(0, 2);
    expect(command).toEqual([expect.stringMatching(/\/node$/), join(probe, "main.mjs")]);
    await expect(page.getByText("测试 Provider 已连接")).toBeVisible();
    expect(await (await request.get(`${url}/api/probe`)).json()).toEqual({ status: "ready" });

    await control("stop");
    await expect(page.getByText("测试 Provider 已连接")).toHaveCount(0);
    expect((await request.get(`${url}/api/probe`)).status()).toBe(404);
    expect(() => process.kill(opened.pid, 0)).toThrow(expect.objectContaining({ code: "ESRCH" }));
    runtime.kill("SIGTERM");
    expect(await closed, stderr).toBe(0);
  } finally {
    if (runtime.exitCode === null && runtime.signalCode === null) runtime.kill("SIGTERM");
    await closed;
    await rm(directory, { recursive: true, force: true });
  }
});
