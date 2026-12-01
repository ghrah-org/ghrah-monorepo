import { expect, test } from "@playwright/test";
import { execFile, spawn } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const root = fileURLToPath(new URL("../../", import.meta.url));
const init = join(root, ".venv/bin/ghrah-init");
const execute = promisify(execFile);

async function start(manifest: string, socket: string) {
  const process = spawn(init, ["--manifest", manifest, "--control-socket", socket], {
    cwd: root, stdio: ["ignore", "pipe", "pipe"],
  });
  let stderr = "";
  let ready;
  process.stderr.setEncoding("utf8").on("data", (data) => { stderr += data; });
  createInterface({ input: process.stdout }).on("line", (line) => {
    const event = JSON.parse(line);
    if (event.event === "ready") ready = event;
  });
  const closed = new Promise((resolve) => {
    process.once("error", resolve);
    process.once("close", resolve);
  });
  async function stop() {
    if (process.exitCode === null && process.signalCode === null) process.kill("SIGTERM");
    expect(await closed, stderr).toBe(0);
  }
  async function control(action: "enable" | "disable", service: string) {
    await execute(join(root, ".venv/bin/ghrah-initctl"), ["--socket", socket, action, service]);
  }
  try {
    await expect.poll(() => ready?.event ?? (stderr || process.exitCode)).toBe("ready");
    return {
      url: ready.services.observer.details.observer_url,
      roomPid: ready.services.room.pid as number,
      stop,
      control,
    };
  } catch (error) {
    if (process.exitCode === null && process.signalCode === null) process.kill("SIGTERM");
    await closed;
    throw error;
  }
}

async function writeOfflineManifest(directory: string, delay: number) {
  const manifest = join(directory, "chat.toml");
  const sample = await readFile(join(root, "examples/agent-room.toml"), "utf8");
  await writeFile(manifest, sample.replaceAll("../ghrah-", `${root}ghrah-`).replace(
    'data_dir = ".ghrah-data/agent-room"',
    `data_dir = ${JSON.stringify(directory)}\nmodel_mode = "offline"\noffline_delay = ${delay}`,
  ));
  return manifest;
}

test("Room 子节点可装卸，父节点恢复后继续同一对话", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-agent-room-"));
  const socket = join(directory, "control.sock");
  let runtime;
  try {
    const manifest = await writeOfflineManifest(directory, 2);
    runtime = await start(manifest, socket);
    await page.goto(runtime.url);
    await expect(page.getByRole("heading", { name: "默认 Agent" })).toBeVisible();
    const room = page.getByRole("region", { name: "对话" });
    const composer = room.getByRole("textbox", { name: "消息" });
    const log = page.getByRole("log", { name: "对话记录" });
    const catalog = await (await request.get(`${runtime.url}/observer/directory`)).json();
    const parent = catalog.nodes.find((node) => node.id === "room.default");
    expect(catalog.nodes).toContainEqual(expect.objectContaining({
      id: "room.composer", slot: "composer", parent: { id: parent.id, owner: parent.owner },
    }));
    await composer.fill("记住苹果");
    const post = page.waitForResponse(
      (response) => response.url().endsWith("/api/room/chat") && response.request().method() === "POST",
    );
    await composer.press("Enter");
    const accepted = await post;
    expect(accepted.ok()).toBe(true);
    const first = await accepted.json();
    expect(first).toMatchObject({ state: "queued", created: true });
    await expect(log.getByText("正在生成回复")).toBeVisible();
    await expect(log.getByText("收到：记住苹果", { exact: true })).toBeVisible();
    await expect(composer).toHaveValue("");

    const data = { text: "记住苹果", client_request_id: first.client_request_id };
    const echo = await request.post(`${runtime.url}/api/room/chat`, { data });
    expect(await echo.json()).toMatchObject({ message_id: first.message_id, created: false });
    expect((await request.post(`${runtime.url}/api/room/chat`, { data: { ...data, text: "另一个内容" } })).status()).toBe(409);
    expect((await request.post(`${runtime.url}/api/room/chat`, { data: [1] })).status()).toBe(400);

    await composer.fill("上次说了什么？");
    await room.evaluate((element) => { element.dataset.testInstance = "same-room"; });
    await runtime.control("disable", "room-composer");
    await expect(composer).toHaveCount(0);
    await expect(log.getByText("收到：记住苹果", { exact: true })).toBeVisible();
    expect((await request.get(`${runtime.url}/api/room/chat`)).status()).toBe(200);
    expect((await request.post(`${runtime.url}/api/room/chat`, { data })).status()).toBe(404);
    await runtime.control("enable", "room-composer");
    await expect(composer).toHaveValue("上次说了什么？");
    await expect(room).toHaveAttribute("data-test-instance", "same-room");
    await page.getByRole("button", { name: "发送" }).click();
    await expect(log.getByText("收到：上次说了什么？。上一条是：记住苹果")).toBeVisible();
    await page.reload();
    await expect(log.getByText("收到：记住苹果", { exact: true })).toBeVisible();

    process.kill(runtime.roomPid, "SIGKILL");
    await expect(room).toHaveCount(0);
    expect((await request.get(`${runtime.url}/api/room/chat`)).status()).toBe(404);
    expect((await request.post(`${runtime.url}/api/room/chat`, { data })).status()).toBe(404);
    await runtime.control("enable", "room");
    await expect(log.getByText("收到：记住苹果", { exact: true })).toBeVisible();
    await expect(composer).toHaveCount(0);
    expect((await request.post(`${runtime.url}/api/room/chat`, { data })).status()).toBe(404);
    await runtime.control("enable", "room-composer");
    await expect(composer).toBeVisible();

    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    await page.goto(runtime.url);
    await expect(log.getByText("收到：上次说了什么？。上一条是：记住苹果")).toBeVisible();
    const snapshot = await (await request.get(`${runtime.url}/api/room/chat`)).json();
    expect(snapshot.turns).toHaveLength(2);
    expect(snapshot.turns[0]).toMatchObject({ message_id: first.message_id, reply_to: first.message_id });
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});

test("长对话只滚动消息列表，输入框和连接状态栏保留在视口内", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-room-layout-"));
  let runtime;
  try {
    const manifest = await writeOfflineManifest(directory, 0);
    runtime = await start(manifest, join(directory, "control.sock"));
    const message = Array.from({ length: 48 }, (_, index) => `第 ${index + 1} 行消息`).join("\n");
    const accepted = await request.post(`${runtime.url}/api/room/chat`, {
      data: { text: message, client_request_id: "long-history" },
    });
    expect(accepted.ok()).toBe(true);
    await page.goto(runtime.url);
    const room = page.getByRole("region", { name: "对话" });
    const history = room.getByRole("log", { name: "对话记录" });
    const composer = room.getByRole("textbox", { name: "消息" });
    const send = room.getByRole("button", { name: "发送" });
    const connection = page.getByRole("status").filter({ hasText: "已连接" });
    await expect(history.getByText(/^收到：第 1 行消息/)).toBeAttached();
    for (const viewport of [{ width: 1280, height: 720 }, { width: 390, height: 360 }]) {
      await page.setViewportSize(viewport);
      await expect(room).toBeInViewport({ ratio: 1 });
      await expect(composer).toBeInViewport({ ratio: 1 });
      await expect(send).toBeInViewport({ ratio: 1 });
      await expect(connection).toBeInViewport({ ratio: 1 });
      const composerPosition = await composer.boundingBox();
      await history.evaluate((element) => { element.scrollTop = 0; });
      await history.evaluate((element) => { element.scrollTop = element.scrollHeight; });
      expect(await history.evaluate((element) => element.scrollTop)).toBeGreaterThan(0);
      expect(await composer.boundingBox()).toEqual(composerPosition);
      expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBe(viewport.height);
    }
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
