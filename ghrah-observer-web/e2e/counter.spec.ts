import { expect, test } from "@playwright/test";
import { execFile, spawn } from "node:child_process";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const workspace = fileURLToPath(new URL("../../", import.meta.url));
const bin = join(workspace, ".venv", "bin");
const execute = promisify(execFile);

async function fixture(backend: "python" | "node" = "python") {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-counter-e2e-"));
  const data = join(directory, "counter");
  const manifest = join(directory, "distribution.toml");
  const socket = join(directory, "control.sock");
  const selectBackend = async (implementation: typeof backend) => {
    const sample = implementation === "node" ? "observer-counter-node.toml" : "observer-counter.toml";
    let text = await readFile(join(workspace, "examples", sample), "utf8");
    text = text.replaceAll("../ghrah-", `${workspace}ghrah-`);
    text = text.replace(/\.ghrah-data\/counter(?:-node)?/, data);
    await writeFile(manifest, text);
  };
  await selectBackend(backend);
  return { directory, data, manifest, socket, selectBackend };
}

async function start({ manifest, socket }: Awaited<ReturnType<typeof fixture>>) {
  const child = spawn(join(bin, "ghrah-init"), ["--manifest", manifest, "--control-socket", socket], {
    cwd: workspace,
    stdio: ["ignore", "pipe", "pipe"],
  });
  const events: any[] = [];
  let stderr = "";
  child.stderr.setEncoding("utf8").on("data", (value) => { stderr += value; });
  createInterface({ input: child.stdout }).on("line", (line) => events.push(JSON.parse(line)));
  const closed = new Promise<number | null>((resolve, reject) => {
    child.once("error", reject);
    child.once("close", resolve);
  });
  const stop = async () => {
    if (child.exitCode === null && child.signalCode === null) child.kill("SIGTERM");
    const code = await closed;
    expect(code, stderr).toBe(0);
    return events.at(-1);
  };
  try {
    await expect.poll(() => events[0]).toBeDefined();
    expect(events[0], stderr).toMatchObject({ event: "ready", service_count: 2 });
  } catch (error) {
    if (child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
    await closed;
    throw error;
  }
  const control = async (action: string, id?: string) =>
    JSON.parse((await execute(join(bin, "ghrah-initctl"), ["--socket", socket, action, ...(id ? [id] : [])])).stdout).result;
  return {
    child, events, closed, stop, control,
    url: events[0].services.observer.details.observer_url,
    ready: events[0],
  };
}

function hasExited(pid: number) {
  try {
    process.kill(pid, 0);
    return false;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ESRCH") throw error;
    return true;
  }
}

async function hasStopped(pid: number) {
  try {
    const status = (await execute("ps", ["-o", "stat=", "-p", String(pid)])).stdout.trim();
    return !status || status.startsWith("Z");
  } catch (error) {
    if ((error as { code?: number }).code !== 1) throw error;
    return true;
  }
}

for (const backend of ["python", "node"] as const) {
  test.describe(backend, () => {
    test("同一页面装载、计数、卸载、重装和整机重启", async ({ page, request }) => {
      const files = await fixture(backend);
      let runtime: Awaited<ReturnType<typeof start>> | undefined;
      try {
        runtime = await start(files);
        await page.goto(runtime.url);
        await expect(page.getByText("暂无可用构件")).toBeVisible();
        await expect(page.getByRole("status")).toHaveText("已连接");
        await page.evaluate(() => { Reflect.set(window, "observerE2e", "same-observer-page"); });

        const first = await runtime.control("enable", "counter");
        expect(first).toMatchObject({ phase: "ready", details: { value: 0 } });
        if (backend === "node" && process.platform === "linux") {
          const command = await readFile(`/proc/${first.pid}/cmdline`, "utf8");
          expect(command.split("\u0000").slice(0, 2)).toEqual([
            expect.stringMatching(/\/node$/), join(workspace, "ghrah-counter-node/src/main.mjs"),
          ]);
        }
        await expect(page.getByRole("heading", { name: "计数器" })).toBeVisible();
        await expect(page.getByLabel("当前计数")).toHaveText("0");
        const response = page.waitForResponse((result) => result.url().endsWith("/api/counter/increment"));
        await page.getByRole("button", { name: "+1" }).click();
        expect(await (await response).json()).toEqual({ value: 1 });
        await expect(page.getByLabel("当前计数")).toHaveText("1");
        expect(JSON.parse(await readFile(join(files.data, "counter.json"), "utf8"))).toEqual({ schema: 1, value: 1 });

        await runtime.control("disable", "counter");
        await expect(page.getByRole("heading", { name: "计数器" })).toHaveCount(0);
        expect((await request.post(`${runtime.url}/api/counter/increment`)).status()).toBe(404);
        expect(hasExited(first.pid)).toBe(true);

        const second = await runtime.control("enable", "counter");
        expect(second.instance_id).not.toBe(first.instance_id);
        await expect(page.getByLabel("当前计数")).toHaveText("1");
        expect(await page.evaluate(() => Reflect.get(window, "observerE2e"))).toBe("same-observer-page");
        expect((await runtime.control("status")).observer.pid).toBe(runtime.ready.services.observer.pid);
        await page.getByRole("button", { name: "+1" }).click();
        await expect(page.getByLabel("当前计数")).toHaveText("2");

        const stopped = await runtime.stop();
        expect(stopped).toMatchObject({
          event: "stopped", kernel_pid: runtime.ready.kernel_pid, kernel_exit_code: 0,
          services_stopped: ["counter", "observer", "names"],
        });
        expect(hasExited(second.pid)).toBe(true);
        runtime = await start(files);
        await runtime.control("enable", "counter");
        await page.goto(runtime.url);
        await expect(page.getByLabel("当前计数")).toHaveText("2");
      } finally {
        await runtime?.stop();
        await rm(files.directory, { recursive: true, force: true });
      }
    });

    test("损坏文件不发布，实例故障后撤回页面和路由", async ({ page, request }) => {
      const files = await fixture(backend);
      let runtime: Awaited<ReturnType<typeof start>> | undefined;
      try {
        await mkdir(files.data);
        const dataFile = join(files.data, "counter.json");
        await writeFile(dataFile, "damaged");
        runtime = await start(files);
        await page.goto(runtime.url);
        await expect(runtime.control("enable", "counter")).rejects.toThrow();
        expect(await readFile(dataFile, "utf8")).toBe("damaged");
        await expect(page.getByText("暂无可用构件")).toBeVisible();
        expect(await (await request.get(`${runtime.url}/observer/directory`)).json()).toEqual({ schema: 1, nodes: [] });

        await writeFile(dataFile, JSON.stringify({ schema: 1, value: 0 }));
        const active = await runtime.control("enable", "counter");
        await expect(page.getByLabel("当前计数")).toHaveText("0");
        const outcomes = await Promise.all(
          Array.from({ length: 5 }, () => request.post(`${runtime!.url}/api/counter/increment`)),
        );
        expect(outcomes.every((response) => response.ok())).toBe(true);
        const values = await Promise.all(outcomes.map(async (response) => (await response.json()).value));
        expect(values.sort()).toEqual([1, 2, 3, 4, 5]);
        expect(JSON.parse(await readFile(dataFile, "utf8")).value).toBe(5);

        process.kill(active.pid, "SIGKILL");
        await expect(page.getByRole("heading", { name: "计数器" })).toHaveCount(0);
        await expect.poll(async () => (await runtime!.control("status")).counter.phase).toBe("failed");
        expect((await request.get(`${runtime.url}/api/counter`)).status()).toBe(404);
        await runtime.control("enable", "counter");
        await page.reload();
        await expect(page.getByLabel("当前计数")).toHaveText("5");
      } finally {
        await runtime?.stop();
        await rm(files.directory, { recursive: true, force: true });
      }
    });

    test("内核意外退出时已装载服务一起结束", async () => {
      const files = await fixture(backend);
      let runtime: Awaited<ReturnType<typeof start>> | undefined;
      try {
        runtime = await start(files);
        const counter = await runtime.control("enable", "counter");
        const { kernel_pid: kernel, services } = runtime.ready;
        process.kill(kernel, "SIGKILL");
        expect(await runtime.closed).toBe(1);
        expect(runtime.events.at(-1)).toMatchObject({ event: "failed", kernel_pid: kernel });
        for (const pid of [services.names.pid, services.observer.pid, counter.pid]) {
          await expect.poll(() => hasStopped(pid)).toBe(true);
        }
      } finally {
        if (runtime?.child.exitCode === null) await runtime.stop();
        await rm(files.directory, { recursive: true, force: true });
      }
    });
  });
}

test("Python、Node.js 和 Python 依次接管的数据只允许一个写者", async ({ request }) => {
  const files = await fixture();
  let runtime: Awaited<ReturnType<typeof start>> | undefined;
  let competitor: Awaited<ReturnType<typeof start>> | undefined;
  try {
    for (const [index, backend] of (["python", "node", "python"] as const).entries()) {
      await files.selectBackend(backend);
      runtime = await start(files);
      const counter = await runtime.control("enable", "counter");
      expect(counter.details.value).toBe(index);

      if (index < 2) {
        await files.selectBackend(backend === "python" ? "node" : "python");
        competitor = await start({ ...files, socket: join(files.directory, "competitor.sock") });
        await expect(competitor.control("enable", "counter")).rejects.toThrow();
        expect((await request.get(`${competitor.url}/api/counter`)).status()).toBe(404);
        await competitor.stop();
        competitor = undefined;
      }

      const response = await request.post(`${runtime.url}/api/counter/increment`);
      expect(await response.json()).toEqual({ value: index + 1 });
      await runtime.stop();
      runtime = undefined;
    }
    expect(JSON.parse(await readFile(join(files.data, "counter.json"), "utf8"))).toEqual({
      schema: 1, value: 3,
    });
  } finally {
    await competitor?.stop();
    await runtime?.stop();
    await rm(files.directory, { recursive: true, force: true });
  }
});
