import { expect } from "@playwright/test";
import { execFile, spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { copyFile, mkdir, readFile, writeFile } from "node:fs/promises";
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
  let python = join(root, ".venv/bin/python");
  let cwd = root;
  let env = process.env;
  let command = [join(root, "ghrah-service-manager/tests/fixture_runtime.py"), "--fixture", manifest, "--control-socket", socket];
  if (generation && release) {
    // 安装代的运行描述受摘要保护。沿用发布端口，串行运行，在独立 HOME 中准备默认模型库。
    const file = join(generation, "runtime-plan.json");
    python = join(generation, "env/.venv/bin/python");
    cwd = dirname(manifest);
    env = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
      !key.startsWith("GHRAH_") && !key.startsWith("AGENTCONF_")));
    Object.assign(env, { HOME: cwd, XDG_CONFIG_HOME: cwd, GHRAH_HOME: cwd });
    const models = join(cwd, ".agentconf");
    await mkdir(models, { recursive: true });
    if (existsSync(release.agentconf)) {
      await copyFile(release.agentconf, join(models, "config.db"));
    }
    command = ["-I", "-B", "-m", "ghrah_service_manager", "--runtime-plan", file,
      "--data-root", join(cwd, "data"), "--instance-root", cwd, "--control-socket", socket];
  }
  const runtime = spawn(python, command, { cwd, env, stdio: ["ignore", "pipe", "pipe"] });
  let stderr = "";
  let ready: Ready | undefined;
  runtime.stderr.setEncoding("utf8").on("data", (data) => { stderr += data; });
  createInterface({ input: runtime.stdout }).on("line", (line) => {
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
    expect(result, stderr).toBe(0);
  }
  async function control(action: "start" | "stop", service: string) {
    await execute(join(root, ".venv/bin/ghrah-servicectl"), ["--socket", socket, action, service]);
  }
  try {
    await expect.poll(() => ready?.event ?? (stderr || runtime.exitCode)).toBe("ready");
    const url = ready?.services.observer?.details.observer_url;
    if (!ready || typeof url !== "string") throw new Error("启动回执缺少 Observer 地址");
    return { url, services: ready.services, stop, control, logs: () => stderr };
  } catch (error) {
    terminate();
    await closed;
    throw error;
  }
}
