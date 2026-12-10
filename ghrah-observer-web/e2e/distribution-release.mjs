// SPDX-License-Identifier: Apache-2.0
import { chromium, expect } from "@playwright/test";
import { execFile } from "node:child_process";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { promisify } from "node:util";

const exec = promisify(execFile);
const distro = process.argv[2];
const address = process.env.GHRAH_OBSERVER_URL;
const evidence = process.env.GHRAH_EVIDENCE_DIR;
const upstream = distro === "ghrah" || distro === "full";
const project = distro !== "agent-room";
const room = distro === "agent-room" || distro === "full";
const abilities = distro === "subject-abilities" || upstream;
const expectedNodes = [
  ...(project ? ["project.management"] : []),
  ...(room ? ["room.default", "room.composer"] : []),
  ...(abilities ? ["agentconf.connections"] : []),
];

const browser = await chromium.launch();
const context = await browser.newContext();
const page = await context.newPage();
await context.tracing.start({ screenshots: true, snapshots: true });
try {
  async function catalog(url) {
    const response = await context.request.get(`${url}/observer/directory`);
    return response.ok() ? (await response.json()).nodes.map((node) => node.id).sort() : [];
  }

  if (distro === "ghrah") expect(address).toBe("http://127.0.0.1:4112");
  await expect.poll(() => catalog(address), { timeout: 20_000 }).toEqual(expect.arrayContaining(expectedNodes));
  const nodes = await catalog(address);
  if (distro === "ghrah") {
    expect(nodes).not.toContain("room.default");
    expect(nodes).not.toContain("room.composer");
    expect((await context.request.get(`${address}/api/room/chat`)).status()).toBe(404);
  }
  if (project) {
    const create = await context.request.post(`${address}/api/subject/project/project-create`, {
      data: { name: "发行版验收项目", request_id: "distribution-release-project" },
    });
    await expect(create).toBeOK();
    const listed = await context.request.post(`${address}/api/subject/project/project-list`, { data: {} });
    await expect(listed).toBeOK();
    expect((await listed.json()).items.some((item) => item.name === "发行版验收项目")).toBe(true);
  }

  await page.goto(address);
  if (project) {
    await expect(page.getByRole("button", { name: "发行版验收项目", exact: true })).toBeVisible();
  }
  if (room) {
    const chat = page.getByRole("region", { name: "对话" });
    await chat.getByRole("textbox", { name: "消息" }).fill("验证安装代的 Room 路径");
    await chat.getByRole("button", { name: "发送" }).click();
    await expect(chat.getByText("发行版验收回环回复", { exact: true })).toHaveCount(1, { timeout: 20_000 });
  }
  if (abilities) {
    for (const endpoint of ["/api/core/ability/catalog-groups", "/api/agentconf/status"]) {
      await expect(await context.request.post(`${address}${endpoint}`, { data: {} })).toBeOK();
    }
  }

  if (upstream) {
    const ready = JSON.parse(await readFile(join(evidence, "ready.json"), "utf8"));
    const old = ready.init.services;
    process.kill(old.observer.pid, "SIGKILL");
    let current;
    await expect.poll(async () => {
      const { stdout } = await exec(process.env.GHRAH_RELEASE_GHRAH,
        ["distro", "status", "release-check", "--json"]);
      current = JSON.parse(stdout).data;
      const observer = current.init?.services?.observer;
      return observer?.phase === "ready" && observer.pid !== old.observer.pid;
    }, { timeout: 20_000 }).toBe(true);
    const recoveredAddress = current.addresses.observer;
    if (distro === "ghrah") expect(recoveredAddress).toBe(address);
    await expect.poll(() => catalog(recoveredAddress), { timeout: 20_000 }).toEqual(nodes);
    for (const [key, service] of Object.entries(old)) {
      if (key !== "observer" && service.pid) expect(current.init.services[key].pid).toBe(service.pid);
    }
    await page.goto(recoveredAddress);
    if (room) {
      await expect(page.getByText("发行版验收回环回复", { exact: true })).toHaveCount(1);
    } else {
      await expect(page.getByRole("button", { name: "发行版验收项目", exact: true })).toBeVisible();
    }
  }
  await page.screenshot({ path: join(evidence, "browser.png") });
  console.log(JSON.stringify({ distro, observer_nodes: nodes, project, room, abilities }));
} finally {
  await context.tracing.stop({ path: join(evidence, "browser-trace.zip") });
  await browser.close();
}
