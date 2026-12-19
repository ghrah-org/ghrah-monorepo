import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdir, mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { root, start, writeAgentconfManifest } from "./observer-runtime.ts";

test("模型设置、Project Agent 启动与受管对话共用 Agentconf 端点", async ({ page, request }) => {
  const secret = "fixture-api-token";
  type RequestRecord = { url: string | undefined; authorization: string | undefined; payload: unknown };
  const calls: RequestRecord[] = [];
  const upstream = createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    calls.push({
      url: req.url, authorization: req.headers.authorization,
      payload: JSON.parse(Buffer.concat(chunks).toString()),
    });
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ choices: [{ message: { content: "本地模型回复" } }] }));
  });
  const directory = await mkdtemp(join(tmpdir(), "ghrah-model-settings-"));
  let runtime;
  try {
    await new Promise<void>((resolve, reject) => upstream.once("error", reject).listen(0, "127.0.0.1", resolve));
    const address = upstream.address();
    if (!address || typeof address === "string") throw new Error("无法取得本地模型地址");
    const origin = "http://127.0.0.1:" + address.port;
    const socket = join(directory, "control.sock");
    const database = join(directory, "agentconf", "config.db");
    const dbSetting = "agentconf_db_path = " + JSON.stringify(database);
    const workspace = join(directory, "work");
    await mkdir(workspace);
    const manifest = await writeAgentconfManifest(directory, database);
    runtime = await start(manifest, socket);
    const url = runtime.url;
    async function post(action: string, data: object = {}) {
      const response = await request.post(url + "/api/" + action, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }
    const project = (action: string, data: object) => post("subject/project/" + action, data);
    expect(await post("subject/agent-templates/endpoints")).toEqual({ items: [], next_cursor: null });
    await expect(stat(database)).rejects.toMatchObject({ code: "ENOENT" });
    await page.goto(url);
    const entry = page.locator(".project-profile .instance-menu-trigger");
    await entry.click();
    await page.getByRole("menuitem", { name: "模型与 MCP 管理" }).click();
    const settings = page.getByRole("dialog", { name: "实例设置", exact: true });
    const nav = settings.getByRole("navigation", { name: "实例设置导航" });
    await expect(nav.getByRole("button", { name: "模型与 MCP" })).toHaveAttribute("aria-current", "page");
    await settings.getByRole("button", { name: "新建提供商" }).click();
    const provider = settings.getByRole("dialog", { name: "提供商详情" });
    const theme = await page.addStyleTag({ content: `:root {
      --ghrah-ui-color-surface: #f3f5f7;
      --ghrah-ui-color-field: #d6e1ed;
      --ghrah-ui-font-size-body: 1rem;
      --ghrah-ui-border-width: 2px;
      --ghrah-ui-space-text-6: 1em;
    }` });
    await expect(provider).toHaveCSS("background-color", "rgb(243, 245, 247)");
    const providerName = provider.getByLabel("名称", { exact: true });
    await expect(providerName).toHaveCSS("background-color", "rgb(214, 225, 237)");
    await expect(providerName).toHaveCSS("font-size", "16px");
    await expect(providerName).toHaveCSS("padding-inline-start", "16px");
    await expect(providerName).toHaveCSS("border-top-width", "2px");
    await theme.evaluate((element) => element.remove());
    await provider.getByLabel("名称", { exact: true }).fill("本机提供方");
    await provider.getByLabel("提供方类型").fill("openai");
    await provider.getByLabel("基础地址").fill(origin + "/v1");
    await provider.getByLabel("密钥", { exact: true }).fill(secret);
    const options = provider.getByLabel("连接选项");
    await options.fill(JSON.stringify({ timeout: 30, retries: 1 }));

    await nav.getByRole("button", { name: "Agent 模板" }).click();
    await expect(settings.getByRole("alertdialog", { name: "未保存的更改" })).toBeVisible();
    await settings.getByRole("button", { name: "继续编辑" }).click();
    await provider.getByRole("button", { name: "保存", exact: true }).click();
    await expect(provider.getByRole("heading", { name: "本机提供方" })).toBeVisible();
    await expect(provider.getByLabel("密钥", { exact: true })).toHaveValue("");
    expect((await stat(database)).mode & 0o077).toBe(0);
    const { items: [saved] } = await post("agentconf/provider-list");
    expect(saved).toMatchObject({ name: "本机提供方", base_url: origin, api_key_configured: true });
    expect(JSON.stringify(await post("agentconf/provider-get", { id: saved.id }))).not.toContain(secret);

    await provider.getByLabel("提供方类型").fill("openai-local");
    await options.fill(JSON.stringify({ timeout: 30, retries: 4 }));
    const changed = await post("agentconf/provider-update", {
      id: saved.id, expected_revision: saved.revision,
      config: { provider_type: "openai-shared", connection_options: { timeout: 5, retries: 1, default_headers: { "X-Other": secret } } },
    });
    await provider.getByRole("button", { name: "保存", exact: true }).click();
    await expect(provider.getByRole("alert")).toContainText("记录已经变化");
    await expect(provider.getByRole("button", { name: "保存", exact: true })).toBeDisabled();
    await provider.getByRole("button", { name: "读取最新配置" }).click();
    const conflict = provider.getByRole("region", { name: "修订冲突" });
    await expect(conflict).toContainText("openai-shared");
    await expect(conflict).not.toContainText(secret);
    await expect(provider.getByLabel("提供方类型")).toHaveValue("openai-local");
    await conflict.getByRole("button", { name: "保留我的修改" }).click();
    await provider.getByRole("button", { name: "保存", exact: true }).click();
    await expect(provider.getByText("已保存。", { exact: true })).toBeVisible();
    const merged = await post("agentconf/provider-get", { id: saved.id });
    expect(merged).toMatchObject({
      provider_type: "openai-local", revision: changed.revision + 1,
      connection_options: { ...changed.connection_options, timeout: 5, retries: 4 },
    });

    await options.fill(JSON.stringify({ ...merged.connection_options, timeout: 12, retries: 7 }));
    await post("agentconf/provider-update", {
      id: saved.id, expected_revision: merged.revision,
      config: { connection_options: { ...merged.connection_options, timeout: 8 } },
    });
    await provider.getByRole("button", { name: "保存", exact: true }).click();
    await expect(provider.getByRole("alert")).toContainText("记录已经变化");
    await provider.getByRole("button", { name: "读取最新配置" }).click();
    await conflict.getByRole("button", { name: "保留我的修改" }).click();
    const optionConflict = conflict.getByRole("region", { name: "连接选项冲突" });
    await expect(optionConflict).toContainText('连接选项["timeout"]');
    await expect(provider.getByRole("button", { name: "保存", exact: true })).toBeDisabled();
    await optionConflict.getByRole("button", { name: "冲突项使用最新值" }).click();
    await provider.getByRole("button", { name: "保存", exact: true }).click();
    await expect(provider.getByText("已保存。", { exact: true })).toBeVisible();
    expect((await post("agentconf/provider-get", { id: saved.id })).connection_options)
      .toEqual({ ...merged.connection_options, timeout: 8, retries: 7 });
    await provider.getByRole("button", { name: "关闭详情" }).click();

    await settings.getByRole("tab", { name: "能力表" }).click();
    const { items: [profile] } = await post("agentconf/capability-list", { model_type: "llm" });
    const { capabilities: limits } = await post("agentconf/capability-get", { model_key: profile.model_key });
    await settings.getByLabel("搜索能力档案").fill(profile.model_key);
    await settings.getByRole("button", { name: profile.model_key, exact: true }).click();
    const capabilities = settings.getByRole("dialog", { name: "能力表详情" });
    await expect(capabilities.getByRole("heading", { name: profile.display_name })).toBeVisible();
    await capabilities.getByRole("button", { name: "关闭详情" }).click();

    const endpointName = " 本地模型端点" + "长".repeat(128) + " ";
    await settings.getByRole("tab", { name: "模型端点" }).click();
    await settings.getByRole("button", { name: "新建模型端点" }).click();
    const endpoint = settings.getByRole("dialog", { name: "模型端点详情" });
    await endpoint.getByLabel("名称", { exact: true }).fill(endpointName);
    await endpoint.getByLabel("模型提供方").selectOption("本机提供方");
    await endpoint.getByLabel("请求模型").fill("fixture-model");
    await endpoint.getByLabel("能力档案").selectOption(profile.model_key);
    await endpoint.getByRole("button", { name: "保存", exact: true }).click();
    await expect(endpoint.getByRole("heading", { level: 2 })).toHaveText(endpointName.trim());
    await endpoint.getByRole("button", { name: "解析预览" }).click();
    await expect(endpoint.getByRole("region", { name: "解析结果" })).toContainText(origin);
    expect(calls).toHaveLength(0);
    await endpoint.getByRole("button", { name: "关闭详情" }).click();
    const unsupported = await post("agentconf/endpoint-create", {
      config: { name: "Ollama 测试端点", provider_name: "本机提供方", model_name: "fixture-model", api_format: "ollama.chat" },
    });
    expect(await post("agentconf/endpoint-resolve", { id: unsupported.id })).toMatchObject({ api_format: "ollama.chat" });
    await settings.getByRole("tab", { name: "提供商" }).click();
    await settings.getByRole("button", { name: "本机提供方", exact: true }).click();
    await expect(provider.getByRole("region", { name: "引用该提供商的模型端点" })).toContainText(endpointName.trim());
    await provider.getByRole("button", { name: "删除", exact: true }).click();
    const deletion = provider.getByRole("alertdialog", { name: "删除确认" });
    await expect(deletion).toContainText(endpointName.trim());
    await expect(deletion.getByRole("button", { name: "确认删除" })).toHaveCount(0);
    await deletion.getByRole("button", { name: "取消" }).click();

    await nav.getByRole("button", { name: "Agent 模板" }).click();
    await settings.getByRole("button", { name: "新建模板" }).click();
    const templateEditor = settings.getByRole("dialog", { name: "新建 Agent 模板" });
    await templateEditor.getByLabel("命名空间").fill("test");
    await templateEditor.getByLabel("名称", { exact: true }).fill("default");
    await templateEditor.getByLabel("显示标题").fill("模型接线模板");
    await templateEditor.getByLabel("模型端点").selectOption({ label: endpointName.trim() });
    await expect(templateEditor.getByLabel("模型端点").locator("option").filter({ hasText: unsupported.name })).toHaveCount(0);
    await templateEditor.getByLabel("温度", { exact: true }).fill("0.28");
    await templateEditor.getByRole("button", { name: "保存模板" }).click();
    await expect(templateEditor).toBeHidden();
    expect(await post("subject/agent-templates/endpoints")).toMatchObject({ items: [endpointName] });
    const { items: [template] } = await post("subject/agent-templates/list");
    expect(template).not.toHaveProperty("prompt");
    expect(template).not.toHaveProperty("model");
    expect((await post("subject/agent-templates/get", { template_id: template.template_id })).model.endpoint_name).toBe(endpointName);
    const { project_id } = await project("project-create", { request_id: "project", name: "模型接线项目" });
    await project("workspace-attach", {
      request_id: "work", project_id, path: workspace, name: "工作目录", expected_revision: 0,
    });
    const { agent_id } = await project("project-agent-create", {
      request_id: "agent", project_id, name: "模型接线 Agent", template_id: template.template_id,
      template_revision: 1, abilities: [],
    });
    const scope = { project_id, agent_id };
    expect((await project("project-agent-get", scope)).core.model_options.temperature).toBe(0.28);
    const templates = settings.getByRole("region", { name: "Agent 模板管理" });
    await templates.getByRole("button", { name: "编辑", exact: true }).click();
    const editing = settings.getByRole("dialog", { name: "编辑 Agent 模板" });
    await editing.getByLabel("显示标题").fill("本地草稿");
    await post("subject/agent-templates/update", {
      template_id: template.template_id, expected_revision: 1, config: { title: "其他人的更新" },
    });
    await editing.getByRole("button", { name: "保存模板" }).click();
    await expect(editing.getByText(/草稿已保留/)).toBeVisible();
    await expect(editing.getByLabel("显示标题")).toHaveValue("本地草稿");
    expect(await post("subject/agent-templates/get", { template_id: template.template_id })).toMatchObject({
      revision: 2, metadata: { title: "其他人的更新" },
    });
    await editing.getByRole("button", { name: "关闭", exact: true }).click();
    await templates.getByRole("alertdialog", { name: "放弃模板编辑" })
      .getByRole("button", { name: "放弃更改" }).click();
    await templates.getByRole("button", { name: "刷新", exact: true }).click();
    await expect(templates.getByText("其他人的更新").first()).toBeVisible();
    // 先让真实归档提交，再丢弃 HTTP 回包，界面只能通过一次点查确认。
    let archives = 0;
    await page.route("**/api/subject/agent-templates/archive", async (route) => {
      archives++;
      const receipt = await route.fetch();
      expect(receipt.ok()).toBeTruthy();
      expect((await receipt.json()).archived_at).toBeTruthy();
      await route.abort("failed");
    });
    await settings.getByRole("button", { name: "归档", exact: true }).click();
    const confirmed = page.waitForResponse((response) =>
      response.url().endsWith("/agent-templates/get") && response.request().postDataJSON().revision === undefined);
    await settings.getByRole("button", { name: "确认归档" }).click();
    expect(await (await confirmed).json()).toMatchObject({
      template_id: template.template_id, revision: 2, archived_at: expect.any(String),
    });
    await expect(settings.getByText("已归档 test.default", { exact: true })).toBeVisible();
    expect(archives).toBe(1);
    expect((await post("subject/agent-templates/list")).items).toHaveLength(0);
    const started = await project("project-agent-start", scope);
    expect(started).toMatchObject({ phase: "ready" });
    expect(started.pid).toBeGreaterThan(0);
    expect((await project("project-agent-get", scope)).core.model_endpoint).toBe(endpointName);
    await project("project-agent-stop", scope);
    await settings.getByRole("button", { name: "关闭实例设置" }).click();
    await page.reload();
    await page.getByRole("button", { name: "模型接线项目", exact: true }).click();
    await page.getByRole("button", { name: "Agent 管理", exact: true }).click();
    await page.getByRole("button", { name: "模型接线 Agent", exact: true }).click();
    const defaults = page.locator("details").filter({ has: page.getByText("Agent 模型默认值", { exact: true }) });
    // 分支加载后才会收起默认设置，等待选中分支再展开。
    await expect(page.getByRole("region", { name: "分支配置" }).getByLabel("分支模型端点")).toHaveValue(endpointName);
    await defaults.getByText("Agent 模型默认值", { exact: true }).click();
    await expect(defaults.getByLabel("模型端点", { exact: true })).toBeVisible();
    await expect(defaults.getByLabel("模型端点")).toHaveValue(endpointName);
    await expect(defaults.locator("datalist option")).toHaveAttribute("value", endpointName);
    await defaults.getByLabel("摘要模型", { exact: true }).fill(endpointName);
    await defaults.getByLabel("摘要输出上限（Token）").fill("8192");
    await defaults.getByLabel("自动压缩阈值（%）").fill("80");
    await defaults.getByLabel("单项答复与工具内容折叠比例（%）").fill("12");
    await defaults.getByLabel("模型端点").fill(unsupported.name);
    await defaults.getByRole("button", { name: "保存新分支默认配置" }).click();
    await expect(defaults.getByText("当前端点不在可选目录中。", { exact: false })).toBeVisible();
    expect((await project("project-agent-get", scope)).core.model_options).toMatchObject({
      compaction_model_endpoint: endpointName, compaction_max_output_tokens: 8192, compaction_threshold: 80, payload_fold_percent: 12,
    });
    await defaults.getByLabel("摘要模型", { exact: true }).fill("");
    await defaults.getByLabel("模型端点").fill(endpointName);
    await defaults.getByRole("button", { name: "保存新分支默认配置" }).click();
    await expect(defaults.getByText("当前端点不在可选目录中。", { exact: false })).toBeHidden();
    expect((await project("project-agent-get", scope)).core.model_options).not.toHaveProperty("compaction_model_endpoint");
    await entry.click();
    await page.getByRole("menuitem", { name: "模型与 MCP 管理" }).click();

    await runtime.control("stop", "agentconf-client");
    await expect(nav.getByRole("button", { name: "模型与 MCP" })).toBeDisabled();
    const gone = await request.post(url + "/api/agentconf/status", { data: {} });
    expect(gone.ok()).toBe(false);
    await runtime.control("start", "agentconf-client");
    await expect(nav.getByRole("button", { name: "模型与 MCP" })).toBeEnabled();
    expect(await post("subject/agent-templates/endpoints")).toMatchObject({ items: [endpointName] });

    await runtime.stop();
    runtime = undefined;
    const roomManifest = join(directory, "room.toml");
    const component = join(directory, "agent-component.toml");
    const agentConfig = join(directory, "agent.toml");
    const roomSource = await readFile(join(root, "examples/agent-room.toml"), "utf8");
    const agentSource = await readFile(join(root, "ghrah-subject/fixed-agent.toml"), "utf8");
    await writeFile(agentConfig,
      `[agent]\nname = "模型接线 Agent"\n[model]\nendpoint_name = ${JSON.stringify(endpointName)}\n${dbSetting}\n`);
    await writeFile(component, agentSource);
    await writeFile(roomManifest, roomSource
      .replace('"../ghrah-subject/fixed-agent.toml"', JSON.stringify(component))
      .replaceAll("../ghrah-", root + "ghrah-")
      .replace('".ghrah-data/agent-room"', JSON.stringify(join(directory, "chat"))));
    runtime = await start(roomManifest, socket);
    expect(runtime.services["agent-runtime"]?.pid).toBeGreaterThan(0);
    await page.goto(runtime.url);
    const composer = page.getByRole("textbox", { name: "消息" });
    await composer.fill("接线校验");
    await composer.press("Enter");
    await expect(page.getByRole("log", { name: "对话记录" }).getByText("本地模型回复")).toBeVisible();
    expect(calls).toEqual([{
      url: "/v1/chat/completions", authorization: "Bearer " + secret,
      payload: {
        model: "fixture-model", messages: [{ role: "user", content: "接线校验" }],
        max_completion_tokens: Math.min(Math.floor(limits.max_context_length / 4), limits.max_output_length ?? 2048),
      },
    }]);
  } finally {
    try {
      if (runtime) await runtime.stop();
    } finally {
      await new Promise<void>((resolve) => upstream.close(() => resolve()));
      await rm(directory, { recursive: true, force: true });
    }
  }
});

test("模型设置可按稳定 ID 改名超长旧端点，引用读取失败有明确状态", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-legacy-model-"));
  const database = join(directory, "config.db");
  let runtime;
  try {
    const endpointId = execFileSync(join(root, ".venv/bin/python"), ["-c", `
from sys import argv
from agentconf import AgentsConfig

with AgentsConfig(argv[1]) as client:
    provider = client.create_provider("fixture", "openai", "https://example.test")
    client.create_model_endpoint(provider.name, "ordinary", "model", "openai.chat_completions")
    legacy = client.create_model_endpoint(provider.name, "旧" * 24000, "model", "openai.chat_completions")
    print(legacy.id)
`, database], { encoding: "utf8" }).trim();
    const manifest = await writeAgentconfManifest(directory, database);
    runtime = await start(manifest, join(directory, "control.sock"));
    await page.goto(runtime.url);
    await page.locator(".project-profile .instance-menu-trigger").click();
    await page.getByRole("menuitem", { name: "模型与 MCP 管理" }).click();
    const settings = page.getByRole("dialog", { name: "实例设置", exact: true });
    const providerButton = settings.getByRole("button", { name: "fixture", exact: true });
    await providerButton.click();
    const provider = settings.getByRole("dialog", { name: "提供商详情" });
    const references = provider.getByRole("region", { name: "引用该提供商的模型端点" });
    await expect(references).toContainText(endpointId);
    await expect(references).toContainText("ordinary");
    await provider.getByRole("button", { name: "关闭详情" }).click();

    const referencesRoute = "**/api/agentconf/provider-references";
    await page.route(referencesRoute, (route) => route.fulfill({
      status: 503, json: { error: "STORAGE_UNAVAILABLE", effect: "PROVIDER_REPORTED_NO_EFFECT" },
    }));
    await providerButton.click();
    await expect(references).toContainText("无法读取引用的模型端点。");
    await expect(references).not.toContainText("没有模型端点引用");
    const failedReferenceRead = page.waitForResponse((response) =>
      response.url().endsWith("/api/agentconf/provider-references"));
    await provider.getByRole("button", { name: "删除", exact: true }).click();
    expect((await failedReferenceRead).status()).toBe(503);
    await expect(references).toContainText("无法读取引用的模型端点。");
    await expect(provider.getByRole("alertdialog", { name: "删除确认" })).toHaveCount(0);
    await provider.getByRole("button", { name: "关闭详情" }).click();
    await page.unroute(referencesRoute);

    await settings.getByRole("tab", { name: "模型端点" }).click();
    await expect(settings.getByRole("button", { name: "ordinary", exact: true })).toBeVisible();
    await settings.getByRole("button", { name: new RegExp(endpointId) }).click();
    const endpoint = settings.getByRole("dialog", { name: "模型端点详情" });
    const name = endpoint.getByLabel("名称", { exact: true });
    await expect(endpoint.getByText("旧端点名称过长", { exact: false })).toBeVisible();
    await expect(name).toHaveValue("");
    await name.fill("restored");
    await endpoint.getByRole("button", { name: "保存", exact: true }).click();
    await expect(endpoint.getByRole("heading", { name: "restored", exact: true })).toBeVisible();
    const response = await request.post(runtime.url + "/api/agentconf/endpoint-get", { data: { id: endpointId } });
    expect(response.ok()).toBe(true);
    expect(await response.json()).toMatchObject({ id: endpointId, name: "restored", revision: 2 });
    await endpoint.getByRole("button", { name: "关闭详情" }).click();
    await expect(settings.getByRole("button", { name: "ordinary", exact: true })).toBeVisible();
    await expect(settings.getByRole("button", { name: "restored", exact: true })).toBeVisible();
  } finally {
    try {
      if (runtime) await runtime.stop();
    } finally {
      await rm(directory, { recursive: true, force: true });
    }
  }
});
