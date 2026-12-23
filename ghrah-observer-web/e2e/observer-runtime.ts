import { expect } from "@playwright/test";
import { execFile, spawn } from "node:child_process";
import { readFile, unlink, writeFile } from "node:fs/promises";
import { randomUUID } from "node:crypto";
import { createServer } from "node:net";
import { dirname, join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

export const root = fileURLToPath(new URL("../../", import.meta.url));
const execute = promisify(execFile);

export async function writeAgentconfManifest(directory: string, database: string) {
  const manifest = join(directory, "test.toml");
  const dbSetting = "agentconf_db_path = " + JSON.stringify(database);
  const source = await readFile(join(root, "examples/subject-abilities.toml"), "utf8");
  await writeFile(manifest, source.replaceAll("../ghrah-", root + "ghrah-")
    .replace('".ghrah-data/subject-project"', JSON.stringify(join(directory, "subject")))
    .replace('".ghrah-data/core-management"', JSON.stringify(join(directory, "core")))
    .replace('".ghrah-data/abilities"', JSON.stringify(join(directory, "installed")))
    .replace("[settings.agentconf-client]\n", "[settings.agentconf-client]\n" + dbSetting + "\n")
    .replace("[settings.core-abilities]\n", "[settings.core-abilities]\n" + dbSetting + "\n")
    + "\n[settings.project-agent-runtime]\n" + dbSetting + "\n");
  return manifest;
}

interface Ready {
  event: "ready";
  services: Record<string, { pid: number | null; details: Record<string, unknown> }>;
}

export async function start(manifest: string, socket: string, release?: { agentconf: string }) {
  const generation = release && process.env.GHRAH_CHAIN_ACCEPTANCE_GENERATION;
  const windows = process.platform === "win32";
  let python = join(root, windows ? ".venv/Scripts/python.exe" : ".venv/bin/python");
  let cwd = root;
  let planPath: string | undefined;
  const args = [join(root, "ghrah-service-manager/tests/fixture_runtime.py"), "--fixture", manifest, "--control-socket", socket];
  const command = generation && release ? await (async () => {
    const bound = createServer();
    await new Promise<void>((resolve) => bound.listen(0, "127.0.0.1", resolve));
    const address = bound.address();
    await new Promise<void>((resolve) => bound.close(() => resolve()));
    if (!address || typeof address === "string") throw new Error("无法取得隔离 Observer 端口");
    const plan = JSON.parse(await readFile(join(generation, "runtime-plan.json"), "utf8"));
    plan.services.observer.settings.port = address.port;
    for (const service of ["subject", "core-abilities", "agentconf-client"]) {
      plan.services[service].settings.agentconf_db_path = release.agentconf;
    }
    plan.templates["project-agent-runtime"].settings.agentconf_db_path = release.agentconf;
    const file = join(generation, `acceptance-${randomUUID()}.json`);
    await writeFile(file, JSON.stringify(plan));
    planPath = file;
    python = join(generation, "env/.venv/bin/python");
    cwd = dirname(manifest);
    return ["-I", "-m", "ghrah_service_manager", "--runtime-plan", file,
      "--data-root", join(cwd, "data"), "--instance-root", cwd, "--control-socket", socket];
  })() : args;
  const runtime = spawn(python, command, { cwd, stdio: ["ignore", "pipe", "pipe"] });
  let stderr = "";
  let stdout = "";
  let ready: Ready | undefined;
  runtime.stderr.setEncoding("utf8").on("data", (data) => { stderr += data; });
  createInterface({ input: runtime.stdout }).on("line", (line) => {
    stdout += line + "\n";
    const event = JSON.parse(line);
    if (event.event === "ready") ready = event;
  });
  const closed = new Promise((resolve) => {
    runtime.once("error", resolve);
    runtime.once("close", resolve);
  });
  function terminate() {
    if (runtime.exitCode === null && runtime.signalCode === null) runtime.kill("SIGTERM");
  }
  async function stop() {
    terminate();
    const result = await closed;
    if (planPath) await unlink(planPath);
    if (windows && (result === null || result === 1)) return;
    expect(result, stderr).toBe(0);
  }
  async function control(action: "start" | "stop", service: string) {
    await execute(join(root, windows ? ".venv/Scripts/ghrah-servicectl.exe" : ".venv/bin/ghrah-servicectl"), ["--socket", socket, action, service]);
  }
  try {
    await expect.poll(() => ready?.event ?? (stderr || stdout || runtime.exitCode), { timeout: 30_000 }).toBe("ready");
    const url = ready?.services.observer?.details.observer_url;
    if (!ready || typeof url !== "string") throw new Error("启动回执缺少 Observer 地址");
    return { url, services: ready.services, stop, control, logs: () => stderr };
  } catch (error) {
    terminate();
    await closed;
    if (planPath) await unlink(planPath);
    throw error;
  }
}
