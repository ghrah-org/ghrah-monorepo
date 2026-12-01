import { expect } from "@playwright/test";
import { execFile, spawn } from "node:child_process";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

export const root = fileURLToPath(new URL("../../", import.meta.url));
const execute = promisify(execFile);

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
    return { url, services: ready.services, stop, control };
  } catch (error) {
    terminate();
    await closed;
    throw error;
  }
}
