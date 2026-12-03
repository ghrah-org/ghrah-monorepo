import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { root, start, writeAgentconfManifest } from "./observer-runtime.ts";

async function connections(page: Page, url: string) {
  await page.goto(url);
  await page.locator(".project-profile .instance-menu-trigger").click();
  await page.getByRole("menuitem", { name: "模型与 MCP 管理" }).click();
  return page.getByRole("dialog", { name: "实例设置", exact: true });
}

test("旧库中的超大提供商记录可查看和修正，普通端点仍可管理", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-large-provider-"));
  let runtime;
  try {
    const database = join(directory, "config.db");
    const [modelId, mcpId] = execFileSync(join(root, ".venv/bin/python"), ["-c", `
from sys import argv
from agentconf import AgentsConfig

with AgentsConfig(argv[1]) as client:
    client.create_provider("普通提供商", "openai", "https://example.test")
    legacy = client.create_provider("旧" * 13000, "openai", "https://example.test")
    client.create_model_endpoint(legacy.name, "旧提供商端点", "model", "openai.chat_completions")
    client.create_model_endpoint("普通提供商", "普通端点", "model", "openai.chat_completions")
    client.create_mcp_provider("普通认证")
    mcp = client.create_mcp_provider("旧认证", vendor="旧" * 13000, default_binding={
        "target": "http_header", "name": "Authorization", "value_template": "旧" * 22000 + "{{auth}}",
    })
    print(legacy.id, mcp.id)
`, database], { encoding: "utf8" }).trim().split(" ");
    const manifest = await writeAgentconfManifest(directory, database);
    runtime = await start(manifest, join(directory, "control.sock"));
    const settings = await connections(page, runtime.url);

    await expect(settings.getByRole("button", { name: "普通提供商", exact: true })).toBeVisible();
    await settings.getByRole("tab", { name: "模型端点" }).click();
    await expect(settings.getByRole("button", { name: "普通端点", exact: true })).toBeVisible();
    await settings.getByRole("button", { name: "旧提供商端点", exact: true }).click();
    const endpoint = settings.getByRole("dialog", { name: "模型端点详情" });
    await endpoint.getByLabel("请求模型").fill("updated");
    await endpoint.getByRole("button", { name: "保存", exact: true }).click();
    await expect(endpoint.getByRole("status").filter({ hasText: "已保存" })).toBeVisible();
    await endpoint.getByRole("button", { name: "关闭详情" }).click();
    await settings.getByRole("tab", { name: "提供商", exact: true }).click();
    await settings.getByRole("button", { name: new RegExp(modelId!) }).click();
    const provider = settings.getByRole("dialog", { name: "提供商详情" });
    await expect(provider.getByLabel("名称", { exact: true })).toHaveValue("");
    await provider.getByLabel("名称", { exact: true }).fill("已修复的提供商");
    await provider.getByRole("button", { name: "保存", exact: true }).click();
    await expect(provider.getByRole("heading", { name: "已修复的提供商", exact: true })).toBeVisible();
    await provider.getByRole("button", { name: "关闭详情" }).click();

    await settings.getByRole("tab", { name: "MCP", exact: true }).click();
    await settings.getByRole("tab", { name: "MCP 提供商" }).click();
    await expect(settings.getByRole("button", { name: "普通认证", exact: true })).toBeVisible();
    await settings.getByRole("button", { name: "旧认证", exact: true }).click();
    const mcpProvider = settings.getByRole("dialog", { name: "MCP 提供商详情" });
    await expect(mcpProvider.getByLabel("供应方", { exact: true })).toHaveValue("");
    await mcpProvider.getByLabel("供应方", { exact: true }).fill("已修复的供应方");
    await mcpProvider.getByRole("button", { name: "保存", exact: true }).click();
    await expect(mcpProvider.getByRole("status").filter({ hasText: "已保存" })).toBeVisible();
    const response = await request.post(runtime.url + "/api/agentconf/mcp-provider-get", { data: { id: mcpId } });
    expect(response.ok()).toBe(true);
    expect(await response.json()).toMatchObject({
      id: mcpId, revision: 2, vendor: "已修复的供应方", default_binding_truncated: true,
    });
    const state = execFileSync(join(root, ".venv/bin/python"), ["-c", `
from sys import argv
from agentconf import AgentsConfig

with AgentsConfig(argv[1], read_only=True) as client:
    endpoint = client.get_model_endpoint("旧提供商端点")
    assert endpoint.provider_id == argv[2] and endpoint.model_name == "updated"
    assert client.get_provider_by_id(argv[2]).name == "已修复的提供商"
    assert client.get_mcp_provider_by_id(argv[3]).default_binding.value_template == "旧" * 22000 + "{{auth}}"
    print("ok")
`, database, modelId!, mcpId!], { encoding: "utf8" });
    expect(state.trim()).toBe("ok");
  } finally {
    try { if (runtime) await runtime.stop(); }
    finally { await rm(directory, { recursive: true, force: true }); }
  }
});

test("仅授权 MCP 服务动作也可打开无认证详情并静态解析", async ({ page }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-mcp-service-only-"));
  let runtime;
  try {
    const database = join(directory, "config.db");
    execFileSync(join(root, ".venv/bin/python"), ["-c", `
from sys import argv
from agentconf import AgentsConfig

with AgentsConfig(argv[1]) as client:
    client.create_mcp_server("无认证服务", "streamable_http", {"url": "https://example.test/mcp"})
`, database]);
    const manifest = await writeAgentconfManifest(directory, database);
    const source = await readFile(manifest, "utf8");
    await writeFile(manifest, source.replace(/^    "mcp_provider_.+\n/gm, ""));
    runtime = await start(manifest, join(directory, "control.sock"));
    const settings = await connections(page, runtime.url);
    let providerRequests = 0;
    page.on("request", (call) => {
      if (call.url().endsWith("/mcp-provider-list")) providerRequests++;
    });
    await settings.getByRole("tab", { name: "MCP", exact: true }).click();
    await settings.getByRole("button", { name: "无认证服务", exact: true }).click();
    const drawer = settings.getByRole("dialog", { name: "MCP 服务详情" });
    await drawer.getByRole("button", { name: "静态解析" }).click();
    await expect(drawer.getByRole("region", { name: "静态解析结果" })).toContainText("https://example.test");
    expect(providerRequests).toBe(0);

    await drawer.getByLabel("认证方式").selectOption("provider");
    await expect(drawer.getByText("无法读取 MCP 提供商。", { exact: false })).toBeVisible();
    await expect(drawer.getByRole("combobox", { name: "MCP 提供商", exact: true })).toBeDisabled();
    expect(providerRequests).toBe(1);
    await drawer.getByLabel("认证方式").selectOption("none");
    await expect(drawer.getByRole("button", { name: "静态解析" })).toBeEnabled();
  } finally {
    try { if (runtime) await runtime.stop(); }
    finally { await rm(directory, { recursive: true, force: true }); }
  }
});

test("从实例设置配置 MCP 提供商、服务与静态认证绑定", async ({ page, request }) => {
  const secret = "fixture-mcp-key";
  const directory = await mkdtemp(join(tmpdir(), "ghrah-mcp-settings-"));
  let runtime;
  let contacts = 0;
  const upstream = createServer((_request, response) => { contacts++; response.end(); });
  try {
    await new Promise<void>((resolve, reject) => upstream.once("error", reject).listen(0, "127.0.0.1", resolve));
    const address = upstream.address();
    if (!address || typeof address === "string") throw new Error("测试服务缺少回环地址");
    const origin = "http://127.0.0.1:" + address.port;
    const manifest = await writeAgentconfManifest(directory, join(directory, "config.db"));
    runtime = await start(manifest, join(directory, "control.sock"));
    const settings = await connections(page, runtime.url);
    const baseUrl = runtime.url;
    async function call(action: string, data: object = {}) {
      const response = await request.post(baseUrl + "/api/agentconf/" + action, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }

    await settings.getByRole("tab", { name: "MCP", exact: true }).click();
    await expect(settings.getByRole("tab", { name: "MCP 服务" })).toHaveAttribute("aria-selected", "true");
    await settings.getByRole("tab", { name: "MCP 提供商" }).click();
    await settings.getByRole("button", { name: "新建 MCP 提供商" }).click();
    const provider = settings.getByRole("dialog", { name: "MCP 提供商详情" });
    await provider.getByLabel("名称", { exact: true }).fill("共享认证");
    await provider.getByLabel("供应方").fill("测试供应方");
    await provider.getByLabel("密钥", { exact: true }).fill(secret);
    await provider.getByLabel("配置默认绑定").check();
    await settings.getByRole("tab", { name: "模型", exact: true }).click();
    const discard = settings.getByRole("alertdialog", { name: "未保存的连接更改" });
    await expect(discard).toBeVisible();
    await discard.getByRole("button", { name: "继续编辑" }).click();
    await provider.getByRole("button", { name: "保存", exact: true }).click();
    await expect(provider.getByText("已保存。", { exact: true })).toBeVisible();
    await expect(provider.getByLabel("密钥", { exact: true })).toHaveValue("");
    const { items: [identity] } = await call("mcp-provider-list");
    expect(JSON.stringify(identity)).not.toContain(secret);
    await provider.getByRole("button", { name: "关闭详情" }).click();

    await settings.getByRole("tab", { name: "MCP 服务" }).click();
    await settings.getByRole("button", { name: "新建 MCP 服务" }).click();
    const server = settings.getByRole("dialog", { name: "MCP 服务详情" });
    await server.getByLabel("名称", { exact: true }).fill("回环工具");
    await server.getByLabel("MCP 地址").fill(origin + "/mcp?token=fixture-query");
    await server.getByLabel("请求头").fill(JSON.stringify({ "X-Test": secret }));
    await server.getByLabel("认证方式").selectOption("provider");
    await server.getByLabel("MCP 提供商").selectOption(identity.id);
    await server.getByRole("button", { name: "保存", exact: true }).click();
    await expect(server.getByText("已保存。", { exact: true })).toBeVisible();
    await expect(server.getByLabel("MCP 地址")).toHaveValue("");
    await expect(server.getByLabel("请求头")).toHaveValue(JSON.stringify({ "X-Test": "**********" }, null, 2));
    await server.getByRole("button", { name: "静态解析" }).click();
    const preview = server.getByRole("region", { name: "静态解析结果" });
    await expect(preview).toContainText(origin);
    await expect(preview).toContainText("继承");
    await expect(preview).toContainText("Authorization");
    await expect(preview).not.toContainText(secret);
    await expect(preview).not.toContainText("fixture-query");
    expect(contacts).toBe(0);

    const { items: [saved] } = await call("mcp-server-list");
    const updated = await call("mcp-server-update", {
      id: saved.id, expected_revision: saved.revision, config: { settings: { connect_timeout: 12 } },
    });
    await server.getByLabel("名称", { exact: true }).fill("待保存名称");
    await server.getByRole("button", { name: "保存", exact: true }).click();
    await expect(server.getByRole("alert")).toContainText("记录已经变化");
    await server.getByRole("button", { name: "读取最新配置" }).click();
    const conflict = server.getByRole("region", { name: "修订冲突" });
    await expect(conflict).toContainText(String(updated.revision));
    await expect(server.getByLabel("名称", { exact: true })).toHaveValue("待保存名称");
    await conflict.getByRole("button", { name: "放弃草稿并编辑最新配置" }).click();
    await expect(server.getByLabel("连接超时（秒）")).toHaveValue("12");
    await server.getByLabel("绑定方式").selectOption("override");
    await server.getByLabel("绑定名称").fill("X-Override");
    await server.getByRole("button", { name: "保存", exact: true }).click();
    await expect(server.getByText("已保存。", { exact: true })).toBeVisible();
    await server.getByRole("button", { name: "静态解析" }).click();
    await expect(preview).toContainText("覆盖");
    await expect(preview).toContainText("X-Override");
    expect(contacts).toBe(0);
    await server.getByRole("button", { name: "关闭详情" }).click();

    await settings.getByRole("tab", { name: "MCP 提供商" }).click();
    await settings.getByRole("button", { name: "共享认证", exact: true }).click();
    await expect(provider.getByRole("region", { name: "引用的 MCP 服务" })).toContainText("回环工具");
    await provider.getByRole("button", { name: "删除", exact: true }).click();
    const blocked = provider.getByRole("alertdialog", { name: "删除确认" });
    await expect(blocked).toContainText("回环工具");
    await expect(blocked.getByRole("button", { name: "确认删除" })).toHaveCount(0);
    await blocked.getByRole("button", { name: "取消" }).click();
    await provider.getByRole("button", { name: "关闭详情" }).click();

    await settings.getByRole("tab", { name: "MCP 服务" }).click();
    await call("mcp-server-create", {
      config: { name: "只保存的 stdio", transport: "stdio", settings: { command: "/nonexistent/fixture" } },
    });
    await settings.getByRole("button", { name: "刷新", exact: true }).click();
    await expect(settings.getByRole("button", { name: "只保存的 stdio" })).toBeVisible();
    await settings.getByLabel("搜索名称").fill("回环");
    await expect(settings.getByRole("button", { name: "只保存的 stdio" })).toHaveCount(0);
    await settings.getByLabel("搜索名称").clear();
    await settings.getByLabel("传输筛选").selectOption("streamable_http");
    await expect(settings.getByRole("button", { name: "只保存的 stdio" })).toHaveCount(0);
    await settings.getByRole("button", { name: "回环工具", exact: true }).click();
    await server.getByRole("button", { name: "删除", exact: true }).click();
    await server.getByRole("button", { name: "确认删除" }).click();
    await expect(server).toBeHidden();
    await expect(settings.getByRole("button", { name: "回环工具", exact: true })).toHaveCount(0);
    await runtime.control("disable", "agentconf-client");
    await expect(settings.getByRole("navigation").getByRole("button", { name: "模型与 MCP" })).toBeDisabled();
    expect((await request.post(baseUrl + "/api/agentconf/mcp-server-list", { data: {} })).ok()).toBe(false);
    await runtime.control("enable", "agentconf-client");
    await expect(settings.getByRole("navigation").getByRole("button", { name: "模型与 MCP" })).toBeEnabled();
    expect((await call("mcp-server-list")).items.map((item: { name: string }) => item.name)).toEqual(["只保存的 stdio"]);
  } finally {
    try {
      if (runtime) await runtime.stop();
    } finally {
      if (upstream.listening) await new Promise<void>((resolve) => upstream.close(() => resolve()));
      await rm(directory, { recursive: true, force: true });
    }
  }
});

test("旧发行版只有模型许可时仍可启动模型管理", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-model-only-"));
  let runtime;
  try {
    const manifest = await writeAgentconfManifest(directory, join(directory, "config.db"));
    const contents = await readFile(manifest, "utf8");
    await writeFile(manifest, contents.replace(/^    "mcp_(?:provider|server)_[^\n]+\n/gm, ""));
    runtime = await start(manifest, join(directory, "control.sock"));
    const settings = await connections(page, runtime.url);
    await expect(settings.getByRole("tab", { name: "MCP", exact: true })).toBeDisabled();
    await expect(settings.getByRole("button", { name: "新建提供商", exact: true })).toBeEnabled();
    expect((await request.post(runtime.url + "/api/agentconf/mcp-server-list", { data: {} })).ok()).toBe(false);
  } finally {
    try {
      if (runtime) await runtime.stop();
    } finally {
      await rm(directory, { recursive: true, force: true });
    }
  }
});
