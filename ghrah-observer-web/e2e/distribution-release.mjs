// SPDX-License-Identifier: Apache-2.0
import { chromium, expect } from "@playwright/test";
import { execFile } from "node:child_process";
import { access, readFile } from "node:fs/promises";
import { homedir } from "node:os";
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
const cleanModelSetup = distro === "ghrah" || distro === "agent-room";
const endpointName = "deepseek-v4.1-flash";
const expectedNodes = [
  ...(project ? ["project.management"] : []),
  ...(room ? ["room.default", "room.composer"] : []),
  ...(abilities || cleanModelSetup ? ["agentconf.connections"] : []),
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

  async function agentconf(action, data = {}) {
    const response = await context.request.post(`${address}/api/agentconf/${action}`, { data });
    await expect(response).toBeOK();
    return response.json();
  }

  if (distro === "ghrah") expect(address).toBe("http://127.0.0.1:4112");
  await expect.poll(() => catalog(address), { timeout: 20_000 }).toEqual(expect.arrayContaining(expectedNodes));
  const nodes = await catalog(address);
  if (distro === "ghrah") {
    expect(nodes).not.toContain("room.default");
    expect(nodes).not.toContain("room.composer");
    expect((await context.request.get(`${address}/api/room/chat`)).status()).toBe(404);
  }
  if (cleanModelSetup) {
    await expect(access(join(homedir(), ".agentconf", "config.db"))).rejects.toMatchObject({ code: "ENOENT" });
    await agentconf("status");
    expect((await agentconf("endpoint-list")).items).toEqual([]);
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
    if (distro === "agent-room") {
      await chat.getByRole("textbox", { name: "消息" }).fill("验证尚未配置模型的 Room");
      await chat.getByRole("button", { name: "发送" }).click();
      await expect(chat.getByText(/请在模型配置中添加或修复当前端点/)).toBeVisible();
      await chat.getByText("模型配置", { exact: true }).click();
      await expect(chat.getByText(endpointName, { exact: true })).toBeVisible();
      await chat.getByRole("button", { name: "新建提供商" }).click();
      const provider = chat.getByRole("dialog", { name: "提供商详情" });
      await provider.getByLabel("名称", { exact: true }).fill("release-fixture");
      await provider.getByLabel("提供方类型").fill("openai");
      await provider.getByLabel("基础地址").fill(process.env.GHRAH_RELEASE_MODEL_URL);
      await provider.getByRole("button", { name: "保存", exact: true }).click();
      await expect(provider.getByText("已保存。", { exact: true })).toBeVisible();
      await provider.getByRole("button", { name: "关闭详情" }).click();
      await chat.getByRole("tab", { name: "模型端点" }).click();
      await chat.getByRole("button", { name: "新建模型端点" }).click();
      const endpoint = chat.getByRole("dialog", { name: "模型端点详情" });
      await endpoint.getByLabel("名称", { exact: true }).fill(endpointName);
      await endpoint.getByLabel("模型提供方").selectOption("release-fixture");
      await endpoint.getByLabel("请求模型").fill("release-fixture");
      await endpoint.getByRole("button", { name: "保存", exact: true }).click();
      await expect(endpoint.getByText("已保存。", { exact: true })).toBeVisible();
      await endpoint.getByRole("button", { name: "关闭详情" }).click();
      await chat.getByText("模型配置", { exact: true }).click();
    }
    await chat.getByRole("textbox", { name: "消息" }).fill("验证安装代的 Room 路径");
    await chat.getByRole("button", { name: "发送" }).click();
    await expect(chat.getByText("发行版验收回环回复", { exact: true })).toHaveCount(1, { timeout: 20_000 });
  }
  if (abilities) {
    for (const endpoint of ["/api/core/ability/catalog-groups", "/api/agentconf/status"]) {
      await expect(await context.request.post(`${address}${endpoint}`, { data: {} })).toBeOK();
    }
  }
  if (distro === "ghrah") {
    await agentconf("provider-create", {
      config: { name: "release-fixture", provider_type: "openai", base_url: process.env.GHRAH_RELEASE_MODEL_URL },
    });
    await agentconf("endpoint-create", {
      config: { name: endpointName, provider_name: "release-fixture", model_name: "release-fixture", api_format: "openai.chat_completions" },
    });
    expect((await agentconf("endpoint-list", { provider_name: "release-fixture" })).items)
      .toEqual([expect.objectContaining({ name: endpointName })]);
    await access(join(homedir(), ".agentconf", "config.db"));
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
