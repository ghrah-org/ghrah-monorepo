// SPDX-License-Identifier: Apache-2.0
// 在独立用户目录中按顺序打开可信安装代，保留同一份模型与 MCP 设置。
import { chromium, expect, type Page } from "@playwright/test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";

const paths = process.argv.slice(2).map(p => resolve(p));
if (paths.length !== 4) throw new Error("请指定旧版、仅改界面、再改服务、新组件组合的安装代");
const web = "agentconf-settings-web";
const service = "ghrah-agentconf-client";
const plans = await Promise.all(paths.map(async root => {
  const plan = JSON.parse(await readFile(join(root, "runtime-plan.json"), "utf8"));
  const assembly = plan.assembly;
  const members = Object.fromEntries(assembly.lock.members.map((item: { id: string }) => [item.id, item]));
  expect(plan.id).toBe("ghrah");
  expect(Object.keys(members)).toHaveLength(10);
  expect(plan.services["agentconf-client"].settings.agentconf_db_path).toBeUndefined();
  expect(plan.services["agentconf-client"].projections).toEqual([]);
  return { members, profile: assembly.profile, layout: assembly.layout_sha256, pins: assembly.requirements_sha256 };
}));
for (const [index, changed] of [[1, web], [2, service]] as const) {
  const before = plans[index - 1]!;
  const after = plans[index]!;
  expect(after.profile.revision).toBeGreaterThan(before.profile.revision);
  expect(after.members[changed].revision).toBeGreaterThan(before.members[changed].revision);
  expect(after.members[changed].sha256).not.toBe(before.members[changed].sha256);
  for (const name of Object.keys(before.members)) {
    if (name !== changed) expect(after.members[name]).toEqual(before.members[name]);
  }
}
for (const plan of plans.slice(1)) {
  expect(plan.layout).toBe(plans[0]!.layout);
  expect(plan.pins).toBe(plans[0]!.pins);
}
for (const name of [web, service]) expect(plans[3]!.members[name]).toEqual(plans[2]!.members[name]);

const fixture = "fixture-local-no-credential";
const home = await mkdtemp(join(tmpdir(), "settings-"));
const env = Object.fromEntries(Object.entries(process.env).filter(([k]) =>
  !k.startsWith("GHRAH_") && !k.startsWith("AGENTCONF_")));
Object.assign(env, { HOME: home, GHRAH_HOME: home, XDG_CONFIG_HOME: home });

async function check(page: Page, url: string, stage: string) {
  async function post(action: string, data = {}) {
    const reply = await page.request.post(url + "/api/agentconf/" + action, { data });
    expect(reply.ok(), action).toBe(true);
    expect(await reply.text()).not.toContain(fixture);
    return reply.json();
  }
  if (stage === "previous") {
    await post("provider-create", { config: {
      name: "本机样本", provider_type: "openai", base_url: "https://example.invalid/v1", api_key: fixture,
    } });
    await post("endpoint-create", { config: {
      name: "旧模型", provider_name: "本机样本", model_name: "demo", api_format: "openai.chat_completions",
    } });
    await post("mcp-server-create", { config: {
      name: "旧 MCP 服务", transport: "stdio", settings: { command: "/nonexistent/test-only" },
    } });
  }
  await page.goto(url);
  await page.locator(".project-profile .instance-menu-trigger").click();
  await page.getByRole("menuitem", { name: "模型与 MCP 管理" }).click();
  const dialog = page.getByRole("dialog", { name: "实例设置", exact: true });
  await expect(dialog.locator(".connections-note")).toContainText(stage === "previous" || stage === "rollback"
    ? "这些设置写在本机" : "模型和 MCP 连接保存在本机");
  await dialog.getByRole("button", { name: "本机样本", exact: true }).click();
  const form = dialog.getByRole("dialog", { name: "提供商详情" });
  await expect(form.getByLabel("密钥", { exact: true })).toHaveValue("");
  if (stage === "web") {
    await form.getByLabel("提供方类型").fill("local-test");
    await form.getByRole("button", { name: "保存", exact: true }).click();
    await expect(form.getByText("已保存。", { exact: true })).toBeVisible();
  }
  const providers = (await post("provider-list")).items;
  expect(providers).toHaveLength(1);
  const model = await post("provider-get", { id: providers[0].id });
  expect(model.provider_type).toBe(stage === "previous" ? "openai" : "local-test");
  expect(model.api_key_configured).toBe(true);
  const endpoints = (await post("endpoint-list")).items;
  expect(endpoints.map((item: { name: string }) => item.name)).toEqual(["旧模型"]);
  const servers = (await post("mcp-server-list")).items;
  expect(servers.map((item: { name: string }) => item.name)).toEqual(["旧 MCP 服务"]);
  await page.reload();
  await page.locator(".project-profile .instance-menu-trigger").click();
  await page.getByRole("menuitem", { name: "模型与 MCP 管理" }).click();
  await dialog.getByRole("tab", { name: "MCP", exact: true }).click();
  await expect(dialog.getByRole("button", { name: "旧 MCP 服务", exact: true })).toBeVisible();
  return { stage, revision: model.revision, ids: [model.id, endpoints[0].id, servers[0].id] };
}

async function verify(root: string, stage: string, page: Page) {
  const runtime = spawn(join(root, "env/.venv/bin/python"), [
    "-I", "-B", "-m", "ghrah_service_manager", "--runtime-plan", join(root, "runtime-plan.json"),
    "--instance-root", home, "--data-root", join(home, "data"),
  ], { cwd: home, env, stdio: ["ignore", "pipe", "inherit"] });
  const closed = once(runtime, "close");
  const timeout = setTimeout(() => runtime.kill("SIGTERM"), 60000);
  try {
    for await (const line of createInterface({ input: runtime.stdout })) {
      const event = JSON.parse(line);
      if (event.event === "ready") {
        clearTimeout(timeout);
        return await check(page, event.services.observer.details.observer_url, stage);
      }
    }
    throw new Error(stage + " 未就绪");
  } finally {
    clearTimeout(timeout);
    runtime.kill("SIGTERM");
    const [code] = await closed;
    expect(code).toBe(0);
  }
}

const browser = await chromium.launch();
try {
  const runs = [];
  for (const [i, stage] of ["previous", "web", "service", "combined", "rollback"].entries()) {
    const page = await browser.newPage();
    page.setDefaultTimeout(10000);
    const row = await verify(paths[i % paths.length]!, stage, page);
    await page.close();
    expect(row.ids.every(id => typeof id === "string" && id.length > 0)).toBe(true);
    if (runs.length) expect(row.ids).toEqual(runs[0]!.ids);
    expect(row.revision).toBe(i === 0 ? 1 : 2);
    runs.push(row);
  }
  console.log(JSON.stringify({ plans, runs }, null, 2));
} finally {
  await browser.close();
  await rm(home, { recursive: true, force: true });
}
