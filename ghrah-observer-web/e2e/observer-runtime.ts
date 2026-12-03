import { expect } from "@playwright/test";
import { execFile, spawn } from "node:child_process";
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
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
    .replace('workspace_roots = ["."]', "workspace_roots = [" + JSON.stringify(directory) + "]")
    .replace("[settings.agentconf-client]\n", "[settings.agentconf-client]\n" + dbSetting + "\n")
    .replace("[settings.core-abilities]\n", "[settings.core-abilities]\n" + dbSetting + "\n")
    + "\n[settings.project-agent-runtime]\n" + dbSetting + "\n");
  return manifest;
}

interface Ready {
  event: "ready";
  services: Record<string, { pid: number | null; details: Record<string, unknown> }>;
}

export async function start(manifest: string, socket: string) {
  const runtime = spawn(join(root, ".venv/bin/ghrah-init"), [
    "--manifest", manifest, "--control-socket", socket,
  ], { cwd: root, stdio: ["ignore", "pipe", "pipe"] });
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
    expect(await closed, stderr).toBe(0);
  }
  async function control(action: "enable" | "disable", service: string) {
    await execute(join(root, ".venv/bin/ghrah-initctl"), ["--socket", socket, action, service]);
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
