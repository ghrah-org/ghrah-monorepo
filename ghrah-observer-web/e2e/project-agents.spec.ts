import { templateMember } from "./template-member.ts";
import { expect, test } from "@playwright/test";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { DatabaseSync } from "node:sqlite";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { root, start, writeAgentconfManifest } from "./observer-runtime.ts";

async function callerMode(pid: number) {
  const environment = await readFile(`/proc/${pid}/environ`, "utf8");
  return environment.split("\0").find((value) => value.startsWith("GHRAH_PYTHON_CALLER_IPC="));
}

test("按指定模板修订创建 Project Agent，受管启停保持 Workspace 按需绑定", async ({ page, request }) => {
  test.setTimeout(60_000);
  const directory = await mkdtemp(join(tmpdir(), "ghrah-project-agents-"));
  const manifest = join(directory, "test.toml");
  const socket = join(directory, "control.sock");
  const workspace = join(directory, "work");
  let runtime;
  try {
    await mkdir(workspace);
    const source = await readFile(join(root, "examples/subject-abilities.toml"), "utf8");
    await writeFile(manifest, source.replaceAll("../ghrah-", `${root}ghrah-`)
      .replace('".ghrah-data/subject-project"', JSON.stringify(join(directory, "subject")))
      .replace('".ghrah-data/core-management"', JSON.stringify(join(directory, "core")))
      .replace('".ghrah-data/abilities"', JSON.stringify(join(directory, "installed")))
      .replace("[settings.agentconf-client]\n",
        `[settings.agentconf-client]\nagentconf_db_path = ${JSON.stringify(join(directory, "agentconf.db"))}\n`)
      + '\n[settings.project-agent-runtime]\nmodel_mode = "offline"\n');
    runtime = await start(manifest, socket);

    async function post(action: string, data: object) {
      const response = await request.post(`${runtime!.url}/api/${action}`, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }

    const project = (action: string, data: object) => post(`subject/project/${action}`, data);
    const created = await project("project-create", { request_id: "project", name: "迁移项目" });
    const foreign = await project("project-create", { request_id: "foreign", name: "其他项目" });
    const project_id = created.project_id;
    await project("workspace-attach", {
      request_id: "work", project_id, path: workspace, name: "工作目录", expected_revision: 0,
    });
    const converse = { package: "ghrah.core", version: "0.1.0", member: "conversation", kind: "operation" };
    const end = { ...converse, member: "end_task" };
    const sessionInfo = { ...converse, member: "branch_info" };
    const template = await post("subject/agent-templates/create", {
      request_id: "base", config: {
        metadata: { namespace: "test", name: "assistant", title: "示例模板" },
        prompt: { system_prompt: "历史提示词" },
        available_members: [converse, end, sessionInfo].map(templateMember),
      },
    });
    await post("subject/agent-templates/update", {
      template_id: template.template_id, expected_revision: 1,
      config: { prompt: { system_prompt: "新版提示词" } },
    });

    await page.goto(runtime.url);
    await page.getByRole("button", { name: "迁移项目", exact: true }).click();
    await page.getByRole("button", { name: "Agent 管理", exact: true }).click();
    await page.getByRole("button", { name: "新建 Agent" }).click();
    // 暂留默认的 v2 详情，等用户选定 v1 并输入名称后再交付。
    const held = Promise.withResolvers<void>();
    const release = Promise.withResolvers<void>();
    const delivered = Promise.withResolvers<void>();
    await page.route("**/api/subject/agent-templates/get", async (route) => {
      if (route.request().postDataJSON().revision !== 2) return route.continue();
      const response = await route.fetch();
      held.resolve();
      await release.promise;
      await route.fulfill({ response });
      delivered.resolve();
    }, { times: 1 });
    const history = page.waitForResponse("**/api/subject/agent-templates/revisions");
    await page.getByLabel("Agent 模板").selectOption(template.template_id);
    const revisions = (await (await history).json()).items;
    expect(revisions.map((row: { revision: number }) => row.revision)).toEqual([2, 1]);
    for (const row of revisions) expect(row).not.toHaveProperty("available_members");
    await held.promise;
    const selected = page.waitForResponse((response) => response.url().endsWith("/agent-templates/get")
      && response.request().postDataJSON().revision === 1);
    await page.getByLabel("模板修订").selectOption("1");
    expect(await (await selected).json()).toMatchObject({
      template_id: template.template_id, revision: 1, prompt: { system_prompt: "历史提示词" },
    });
    await page.getByLabel("Agent 名称").fill("历史实例");
    release.resolve();
    await delivered.promise;
    await expect(page.getByLabel("模板修订")).toHaveValue("1");
    await expect(page.getByRole("checkbox", { name: /conversation/ })).toBeChecked();
    await expect(page.getByRole("checkbox", { name: /end_task/ })).toBeChecked();
    await page.getByRole("checkbox", { name: /end_task/ }).uncheck();
    await expect(page.getByLabel("Agent 名称")).toHaveValue("历史实例");
    // 服务端已提交，浏览器丢失首次回包。用户明确重试时复用同号。
    const createUrl = "**/api/subject/project/project-agent-create";
    const lost = Promise.withResolvers<{ request_id: string; agent_id: string }>();
    await page.route(createUrl, async (route) => {
      const response = await route.fetch();
      const { agent_id } = await response.json();
      lost.resolve({ request_id: route.request().postDataJSON().request_id, agent_id });
      await route.abort();
    }, { times: 1 });
    const submit = page.getByRole("button", { name: "创建 Agent", exact: true });
    await submit.click();
    const original = await lost.promise;
    await expect(page.getByText(/创建结果待确认/)).toBeVisible();
    const replay = page.waitForResponse(createUrl);
    await page.getByRole("button", { name: "按原请求重试" }).click();
    const reply = await replay;
    expect(reply.request().postDataJSON().request_id).toBe(original.request_id);
    expect(await reply.json()).toMatchObject({ agent_id: original.agent_id, project_id, template_revision: 1 });
    await expect(page.getByRole("textbox", { name: "分支系统提示词", exact: true })).toHaveValue("历史提示词");
    await expect(page.getByText("模板修订 v1")).toBeVisible();
    const rows = await project("project-agent-list", { project_id });
    expect(rows.items).toHaveLength(1);
    const agent_id = rows.items[0].agent_id;
    expect(agent_id).toBe(original.agent_id);
    const subjectDb = new DatabaseSync(join(directory, "subject", "project.sqlite3"), { readOnly: true });
    const coreDb = new DatabaseSync(join(directory, "core", "core.sqlite3"), { readOnly: true });
    try {
      const intents = subjectDb.prepare("SELECT request_id,core_request_id,agent_id FROM agent_creations").all();
      expect(intents).toEqual([{ ...original, core_request_id: expect.any(String) }]);
      expect(coreDb.prepare("SELECT request_id,agent_id FROM agent_creations").all())
        .toEqual([{ request_id: intents[0]!.core_request_id, agent_id }]);
    } finally {
      subjectDb.close();
      coreDb.close();
    }
    const scope = { project_id, agent_id };

    async function inspect(ref: typeof converse, agent = agent_id) {
      const { kind: _, ...member } = ref;
      return post("core/ability/ability-inspect", { agent_id: agent, ref: member });
    }

    expect((await inspect(converse)).allowed).toBe(true);
    expect((await inspect(end)).allowed).toBe(false);
    expect((await inspect(sessionInfo)).allowed).toBe(true);
    expect((await inspect(sessionInfo)).bindings).toEqual(["branch_info"]);
    const initialBindings = await post("core/ability/ability-bindings", { agent_id });
    expect(initialBindings.bindings).toMatchObject([{ name: "branch_info" }]);
    const { kind: _sessionKind, ...sessionRef } = sessionInfo;
    const updated = await post("core/ability/ability-bindings-replace", {
      agent_id, expected_version: initialBindings.version, bindings: [{ ref: sessionRef, name: "session_snapshot" }],
    });
    expect(updated.version).not.toBe(initialBindings.version);
    expect((await inspect(sessionInfo)).bindings).toEqual(["session_snapshot"]);
    const managerAbilities = page.getByRole("region", { name: "Agent 能力管理" });
    const corePackage = managerAbilities.getByRole("region", { name: /^ghrah[.]core / });
    await expect(corePackage.locator(".agent-ability-row-name", { hasText: "conversation" })).toBeVisible();
    await managerAbilities.getByRole("button", { name: "添加成员" }).click();
    await managerAbilities.getByLabel("添加成员的能力包").selectOption("ghrah.fs");
    await managerAbilities.getByLabel("添加成员的版本").selectOption("0.1.0");
    await managerAbilities.getByRole("radio", { name: "ghrah.fs.list_directory" }).check();
    await managerAbilities.getByRole("button", { name: "添加所选成员" }).click();
    const fsPackage = managerAbilities.getByRole("region", { name: /^ghrah[.]fs / });
    await expect(fsPackage.getByRole("switch", { name: /未授权 list_directory/ })).toBeVisible();
    const endMember = corePackage.locator(".agent-ability-members > li").filter({
      has: page.locator(".agent-ability-row-name", { hasText: "end_task" }),
    });
    await endMember.getByRole("switch").click();
    await expect.poll(async () => (await inspect(end)).allowed).toBe(true);
    await endMember.getByLabel("工具名").fill("finish_now");
    await endMember.getByRole("button", { name: "绑定工具", exact: true }).click();
    await expect.poll(async () => (await inspect(end)).bindings).toEqual(["end_task", "finish_now"]);
    await endMember.getByRole("button", { name: "解绑 finish_now" }).click();
    await expect.poll(async () => (await inspect(end)).bindings).toEqual(["end_task"]);
    await endMember.getByRole("switch").click();
    await expect.poll(async () => (await inspect(end)).allowed).toBe(false);
    expect((await inspect(end)).bindings).toEqual([]);
    expect((await inspect(sessionInfo)).bindings).toEqual(["session_snapshot"]);
    const { kind: _, ...endRef } = end;
    const foreignGrant = await request.post(`${runtime.url}/api/subject/project/project-agent-ability-grant`, {
      data: { ...scope, project_id: foreign.project_id, ref: endRef },
    });
    expect(foreignGrant.status()).toBe(404);
    const blank = { project_id, request_id: "blank", name: "空能力", template_id: template.template_id,
      template_revision: 2, abilities: [] };
    const second = await project("project-agent-create", blank);
    const secondScope = { project_id, agent_id: second.agent_id };
    expect(await project("project-agent-create", blank)).toEqual(second);
    expect((await inspect(converse, second.agent_id)).allowed).toBe(false);
    expect((await inspect(end, second.agent_id)).allowed).toBe(false);

    const search = page.getByRole("searchbox", { name: "搜索 Agent" });
    const catalog = page.getByRole("list", { name: "项目 Agent" });
    await search.fill(second.agent_id);
    const secondCard = catalog.getByRole("button", { name: "空能力" });
    await expect(secondCard).toBeVisible();
    await expect(catalog.getByRole("button", { name: "历史实例" })).toHaveCount(0);
    await page.getByLabel("运行状态").selectOption("ready");
    await expect(secondCard).toHaveCount(0);
    await page.getByLabel("运行状态").selectOption("disabled");
    await secondCard.press("Enter");
    const detailPanel = page.getByRole("region", { name: "Agent 详情" });
    const theme = await page.addStyleTag({ content: `:root {
      --ghrah-ui-border-width: 2px;
      --ghrah-ui-font-size-body: 1rem;
      --ghrah-ui-space-text-6: 1em;
    }` });
    await expect(secondCard).toHaveCSS("font-size", "16px");
    await expect(secondCard).toHaveCSS("column-gap", "16px");
    await expect(detailPanel.getByRole("region", { name: "Agent 概览" })).toHaveCSS("border-top-width", "2px");
    await theme.evaluate((element) => element.remove());
    const concurrency = detailPanel.locator('[aria-label="Agent 并发配置"]');
    const slotLimit = concurrency.getByLabel("并发槽位上限");
    const saveConcurrency = concurrency.getByRole("button", { name: "保存并发配置" });
    await expect(concurrency.getByText("继承发行版")).toBeVisible();
    await expect(slotLimit).toHaveValue("");
    await slotLimit.fill("4");
    await saveConcurrency.click();
    await expect(concurrency.getByText("有效上限 4")).toBeVisible();
    expect((await project("project-agent-get", secondScope)).core.execution_policy).toMatchObject({
      configured_slots: 4, effective_slots: 4, default_slots: 1, max_slots: 4,
    });
    expect((await project("project-agent-get", scope)).core.execution_policy.effective_slots).toBe(1);
    await slotLimit.fill("");
    await saveConcurrency.click();
    await expect(concurrency.getByText("有效上限 1")).toBeVisible();
    expect((await project("project-agent-get", secondScope)).core.execution_policy).toMatchObject({
      configured_slots: null, effective_slots: 1,
    });
    await expect(detailPanel.getByRole("heading", { name: "空能力" })).toBeVisible();
    await expect(secondCard).toHaveAttribute("aria-expanded", "true");
    await page.setViewportSize({ width: 410, height: 760 });
    const detailBox = await detailPanel.boundingBox();
    const searchBox = await search.boundingBox();
    expect(detailBox!.y).toBeLessThan(searchBox!.y);
    await detailPanel.getByRole("button", { name: "返回 Agent 目录" }).click();
    await expect(secondCard).toBeFocused();
    await expect(search).toHaveValue(second.agent_id);
    await page.setViewportSize({ width: 1280, height: 720 });
    await search.clear();
    await page.getByLabel("运行状态").selectOption("");
    await catalog.getByRole("button", { name: "历史实例" }).click();

    const forbidden = await request.post(`${runtime.url}/api/subject/project/project-agent-start`, {
      data: { project_id: foreign.project_id, agent_id },
    });
    expect(forbidden.status()).toBe(404);

    await expect(page.getByText("期望状态 · 保持停止")).toBeVisible();
    await page.getByRole("button", { name: "启动 Agent" }).click();
    await expect(page.getByRole("status").filter({ hasText: "运行中" })).toBeVisible();
    await expect(page.getByRole("status").filter({ hasText: "空闲" })).toBeVisible();
    await expect(page.getByText("期望状态 · 保持运行")).toBeVisible();
    const detail = () => project("project-agent-get", scope);
    const first = await detail();
    expect(first.runtime).toMatchObject({ busy: false, turn_id: null });
    const withStatus = await project("project-agent-list", { project_id, include_runtime: true });
    expect(withStatus.items).toEqual(expect.arrayContaining([expect.objectContaining({
      agent_id, runtime: { phase: "ready", desired_state: "running", recovery: null },
    })]));
    expect(first.runtime.pid).toBeGreaterThan(0);
    if (process.platform === "linux") {
      const expected = process.arch === "x64" ? "nonblocking" : "threaded";
      expect(await callerMode(first.runtime.pid)).toBe(`GHRAH_PYTHON_CALLER_IPC=${expected}`);
    }
    expect(first.runtime.instance_id).toBe(first.core.instance_id);
    expect(first.workspace).toMatchObject({ current: null, instance_id: null });
    expect(await project("project-agent-start", scope)).toMatchObject({
      instance_id: first.core.instance_id, desired_state: "running", changed: false,
    });
    await page.getByLabel("展示名称").fill("重新命名的实例");
    await page.getByRole("button", { name: "保存展示" }).click();
    await expect(page.getByRole("button", { name: "重新命名的实例" })).toBeVisible();
    expect((await detail()).core.config_revision).toBe(first.core.config_revision);

    await page.getByRole("button", { name: "停止 Agent" }).click();
    await expect(page.getByRole("status").filter({ hasText: "已停止" })).toBeVisible();
    await expect(page.getByText("期望状态 · 保持停止")).toBeVisible();
    expect((await detail()).workspace.current).toBeNull();
    const defaultPrompt = page.getByRole("textbox", { name: "系统提示词", exact: true });
    const showDefaultConfiguration = async () => {
      if (!await defaultPrompt.isVisible()) {
        await page.getByText("Agent 模型默认值", { exact: true }).click();
      }
    };
    await showDefaultConfiguration();
    await defaultPrompt.fill("下次启动使用");
    await page.getByRole("button", { name: "保存新分支默认配置" }).click();
    await expect.poll(async () => (await detail()).core.system_prompt).toBe("下次启动使用");
    await page.getByRole("button", { name: "归档 Agent" }).click();
    await expect(page.getByRole("button", { name: "恢复 Agent" })).toBeVisible();
    await expect(page.getByRole("button", { name: "启动 Agent" })).toBeHidden();
    await expect(catalog.getByRole("button", { name: "重新命名的实例" })).toHaveCount(0);
    await page.getByLabel("归档状态").selectOption("archived");
    await expect(catalog.getByRole("button", { name: "重新命名的实例" })).toBeVisible();
    await page.getByRole("button", { name: "恢复 Agent" }).click();
    await expect(page.getByRole("button", { name: "启动 Agent" })).toBeVisible();
    await page.getByLabel("归档状态").selectOption("active");
    const restarted = await project("project-agent-start", scope);
    expect(restarted.instance_id).not.toBe(first.core.instance_id);
    await expect(page.getByRole("status").filter({ hasText: "运行中" })).toBeVisible();
    await showDefaultConfiguration();
    await defaultPrompt.fill("尚未保存的草稿");
    process.kill(restarted.pid, "SIGKILL");
    await expect(page.getByRole("status").filter({ hasText: "启动或运行失败" })).toBeVisible();
    await expect(defaultPrompt).toHaveValue("尚未保存的草稿");
    await expect.poll(async () => (await detail()).runtime.phase).toBe("failed");
    expect((await detail()).runtime.desired_state).toBe("running");
    expect((await detail()).workspace.instance_id).toBeNull();
    expect((await detail()).core.instance_id).toBeNull();

    const running = await project("project-agent-start", scope);
    expect(running.phase).toBe("ready");
    const corePid = runtime.services["core-abilities"]?.pid;
    expect(corePid).toBeGreaterThan(0);
    process.kill(corePid!, "SIGKILL");
    await expect.poll(async () => (await detail()).runtime.phase).toBe("failed");
    const unavailable = await detail();
    expect(unavailable.runtime).toMatchObject({ desired_state: "running", busy: null });
    expect(unavailable.core).toBeNull();
    expect(unavailable.workspace.instance_id).toBeNull();
    const failedStart = await request.post(`${runtime.url}/api/subject/project/project-agent-start`, {
      data: secondScope,
    });
    expect(failedStart.ok()).toBe(false);
    expect((await project("project-agent-get", secondScope)).runtime).toMatchObject({
      phase: "failed", desired_state: "running", instance_id: null,
    });
    await runtime.control("start", "core-abilities");
    const beforeShutdown = await project("project-agent-start", scope);
    expect(beforeShutdown.phase).toBe("ready");
    expect((await project("project-agent-start", secondScope)).phase).toBe("ready");
    await project("project-agent-archive", { ...secondScope, expected_revision: second.revision, archived: true });
    await runtime.stop();
    runtime = undefined;
    if (process.platform === "linux") {
      const current = await readFile(manifest, "utf8");
      await writeFile(manifest, current + '\n[python_caller_ipc]\nproject-agent-runtime = "threaded"\n');
    }
    runtime = await start(manifest, socket);
    const restored = await detail();
    expect(restored.runtime).toMatchObject({ phase: "ready", desired_state: "running" });
    if (process.platform === "linux") {
      expect(await callerMode(restored.runtime.pid)).toBe("GHRAH_PYTHON_CALLER_IPC=threaded");
    }
    expect(restored.runtime.instance_id).not.toBe(beforeShutdown.instance_id);
    expect(restored.core).toMatchObject({
      instance_id: restored.runtime.instance_id, system_prompt: "下次启动使用",
    });
    expect(restored.workspace).toMatchObject({ current: null, instance_id: null });
    const archived = await project("project-agent-get", secondScope);
    expect(archived.runtime).toMatchObject({ phase: "disabled", desired_state: "running", instance_id: null });
    expect(archived.core.instance_id).toBeNull();
    const archivedGrant = await request.post(`${runtime.url}/api/subject/project/project-agent-ability-grant`, {
      data: { ...secondScope, ref: endRef },
    });
    expect(archivedGrant.status()).toBe(409);
    expect((await project("project-agent-create", blank)).agent_id).toBe(second.agent_id);

    process.kill(restored.runtime.pid, "SIGKILL");
    await expect.poll(async () => (await detail()).runtime.phase).toBe("failed");
    expect(await project("project-agent-stop", scope)).toMatchObject({ desired_state: "stopped", changed: true });
    expect(await project("project-agent-stop", scope)).toMatchObject({ desired_state: "stopped", changed: false });
    expect(await project("project-agent-stop", secondScope)).toMatchObject({ desired_state: "stopped", changed: true });
    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    const stopped = await detail();
    expect(stopped.runtime).toMatchObject({ phase: "disabled", desired_state: "stopped", instance_id: null });
    expect(stopped.core.instance_id).toBeNull();
    expect(stopped.workspace.current).toBeNull();

    await page.goto(runtime.url);
    await page.getByRole("button", { name: "迁移项目", exact: true }).click();
    await page.getByRole("button", { name: "项目设置", exact: true }).click();
    const policy = page.getByLabel("重启时 Agent 恢复策略");
    await expect(policy).toHaveValue("resume");
    await policy.selectOption("pause");
    await page.getByRole("button", { name: "保存项目", exact: true }).click();
    await expect.poll(async () => (await project("project-get", { project_id })).on_restart).toBe("pause");
    expect((await project("project-agent-start", scope)).phase).toBe("ready");
    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    expect((await detail()).runtime).toMatchObject({
      phase: "disabled", desired_state: "running", recovery: "pause",
    });
    const currentProject = await project("project-get", { project_id });
    await project("project-update", {
      project_id, expected_revision: currentProject.revision, name: currentProject.name,
      description: currentProject.description, on_restart: "drop",
    });
    expect((await project("project-agent-start", scope)).phase).toBe("ready");
    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    expect((await detail()).runtime).toMatchObject({
      phase: "disabled", desired_state: "running", recovery: "drop",
    });
    await page.goto(runtime.url);
    await page.getByRole("button", { name: "迁移项目", exact: true }).click();
    await page.getByRole("button", { name: "Agent 管理", exact: true }).click();
    await expect(page.getByRole("region", { name: "Agent 管理", exact: true })).toBeVisible();
    await runtime.control("stop", "subject-agent-manager");
    await expect(page.getByText("AgentManager 暂不可用。")).toBeVisible();
    await runtime.control("start", "subject-agent-manager");
    await expect(page.getByRole("region", { name: "Agent 管理", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "重新命名的实例" })).toBeVisible();
  } finally {
    if (runtime) await runtime.stop();
    await rm(directory, { recursive: true, force: true });
  }
});

test("Observer 缺少完整授权时，AgentManager 隐藏 ActionChain 并保留只读能力目录", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-agent-manager-grants-"));
  let runtime: Awaited<ReturnType<typeof start>> | undefined;
  try {
    const manifest = await writeAgentconfManifest(directory, join(directory, "agentconf.db"));
    const source = await readFile(manifest, "utf8");
    await writeFile(manifest, source.replace('"project_agent_chain_node",', '')
      .replace('"project_agent_ability_bind",', '')
      .replace('"project_agent_execution_configure",', ''));
    runtime = await start(manifest, join(directory, "control.sock"));
    const post = (path: string, data: object) => request.post(`${runtime!.url}/api/subject/${path}`, { data });
    async function call(path: string, data: object) {
      const result = await post(path, data);
      expect(result.ok(), await result.text()).toBe(true);
      return result.json();
    }
    const { project_id } = await call("project/project-create", { request_id: "project", name: "只读授权项目" });
    const { template_id } = await call("agent-templates/create", {
      request_id: "template", config: { metadata: { namespace: "test", name: "agent" } },
    });
    const { agent_id } = await call("project/project-agent-create", {
      project_id, request_id: "agent", template_id, template_revision: 1, name: "只读 Agent", abilities: [],
    });
    const scope = { project_id, agent_id };
    expect(await call("project/project-get", { project_id })).toMatchObject({
      agent_branch_read: true, agent_action_chain: false, agent_context_write: false, agent_abilities: "read",
      agent_execution_write: false,
      agent_branch_compaction_read: false, agent_branch_compaction_write: false,
    });
    const { items: [branch] } = await call("project/project-agent-branch-directory", scope);
    expect((await post("project/project-agent-chain-branches", { ...scope, branch_id: branch.branch_id })).status()).toBe(404);
    expect((await post("project/project-agent-branch-compaction-status", {
      ...scope, branch_id: "unavailable",
    })).status()).toBe(404);
    expect((await post("project/project-agent-ability-grant", { ...scope })).status()).toBe(404);
    expect((await post("project/project-agent-execution-configure", {
      ...scope, configured_slots: 4, expected_revision: 0,
    })).status()).toBe(404);
    expect((await post("project/project-agent-branch-create", {
      ...scope, name: "不应创建", request_id: "missing-permission",
    })).status()).toBe(404);
    await page.goto(runtime.url);
    await page.getByRole("button", { name: "只读授权项目", exact: true }).click();
    await page.getByRole("button", { name: "Agent 管理", exact: true }).click();
    await page.getByRole("button", { name: "只读 Agent", exact: true }).click();
    await expect(page.getByRole("button", { name: "保存并发配置" })).toHaveCount(0);
    const abilities = page.getByRole("region", { name: "Agent 能力管理" });
    await expect(abilities.getByRole("heading").first()).toBeVisible();
    await expect(abilities.getByRole("button", { name: /授予|绑定/ })).toHaveCount(0);
    const sessions = page.getByRole("region", { name: "分支浏览" });
    await expect(sessions.getByRole("combobox", { name: "分支", exact: true })).toHaveValue(branch.branch_id);
    await expect(sessions.getByRole("region", { name: "分支对话" })).toBeVisible();
    await expect(sessions.getByText("ActionChain", { exact: true })).toHaveCount(0);
    await expect(sessions.getByRole("button", { name: "新建上下文" })).toHaveCount(0);
    await expect(sessions.getByRole("button", { name: "压缩上下文" })).toHaveCount(0);
  } finally {
    if (runtime) await runtime.stop();
    await rm(directory, { recursive: true, force: true });
  }
});

test("登记中断后关闭页面，后台只读补登，重开后按原身份读取", async ({ page, context, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-creation-recovery-"));
  let runtime: Awaited<ReturnType<typeof start>> | undefined;
  try {
    const manifest = await writeAgentconfManifest(directory, join(directory, "agentconf.db"));
    runtime = await start(manifest, join(directory, "control.sock"));
    const url = runtime.url;
    async function post(path: string, data: object) {
      const response = await request.post(url + "/api/subject/" + path, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }
    const { project_id } = await post("project/project-create", { name: "恢复项目", request_id: "p" });
    const { template_id } = await post("agent-templates/create", {
      request_id: "t", config: { metadata: { namespace: "test", name: "recover" } },
    });
    async function openManager(view: typeof page) {
      await view.goto(url);
      await view.getByRole("button", { name: "恢复项目", exact: true }).click();
      await view.getByRole("button", { name: "Agent 管理", exact: true }).click();
    }
    await openManager(page);
    await page.getByRole("button", { name: "新建 Agent" }).click();
    await page.getByLabel("Agent 模板").selectOption(template_id);
    await page.getByLabel("Agent 名称").fill("恢复实例");
    const subject = new DatabaseSync(join(directory, "subject", "project.sqlite3"));
    const core = new DatabaseSync(join(directory, "core", "core.sqlite3"), { readOnly: true });
    try {
      subject.exec("CREATE TRIGGER interrupt BEFORE UPDATE OF agent_id ON agent_creations " +
        "BEGIN SELECT RAISE(ABORT, 'interrupt'); END");
      const response = page.waitForResponse("**/api/subject/project/project-agent-create");
      await page.getByRole("button", { name: "创建 Agent", exact: true }).click();
      expect(await (await response).json()).toMatchObject({
        error: "CREATION_PENDING", effect: "PROVIDER_REPORTED_EFFECT",
      });
      await expect(page.getByText(/创建结果待确认.*登记结果待确认/)).toBeVisible();
      const receipts = core.prepare("SELECT request_id,agent_id FROM agent_creations").all();
      expect(receipts).toHaveLength(1);
      const agent = String(receipts[0]!.agent_id);
      const read = () => subject.prepare("SELECT core_request_id,agent_id FROM agent_creations").all();
      expect(read()).toEqual([{ core_request_id: receipts[0]!.request_id, agent_id: null }]);
      await page.close();
      subject.exec("DROP TRIGGER interrupt");
      await expect.poll(read, { timeout: 12_000 }).toEqual([
        { core_request_id: receipts[0]!.request_id, agent_id: agent },
      ]);
      const reopened = await context.newPage();
      await openManager(reopened);
      const card = reopened.getByRole("button", { name: "恢复实例", exact: true });
      await expect(card).toContainText(agent);
      const details = reopened.waitForResponse("**/api/subject/project/project-agent-get");
      await card.click();
      expect(await (await details).json()).toMatchObject({
        agent_id: agent, project_id, template_id, template_revision: 1, core: { instance_id: null },
      });
      expect(core.prepare("SELECT request_id,agent_id FROM agent_creations").all()).toEqual(receipts);
    } finally {
      subject.close();
      core.close();
    }
  } finally {
    if (runtime) await runtime.stop();
    await rm(directory, { recursive: true, force: true });
  }
});

test("旧修订未受理时提示具体字段，修订后由用户明确切换再创建", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-template-policy-"));
  let runtime: Awaited<ReturnType<typeof start>> | undefined;
  try {
    const manifest = await writeAgentconfManifest(directory, join(directory, "agentconf.db"));
    runtime = await start(manifest, join(directory, "control.sock"));
    const url = runtime.url;
    async function post(path: string, data: object) {
      const response = await request.post(url + "/api/subject/" + path, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }
    const { project_id } = await post("project/project-create", { name: "配置项目", request_id: "p" });
    const path = { scope: "agent", workspace_role: "default", access: "read" };
    const { template_id } = await post("agent-templates/create", { request_id: "t", config: {
      metadata: { namespace: "test", name: "writer" },
      model: { model_overrides: { temperature: 0, max_tokens: 64 } },
      context_policy: { window: { size: 256 }, overrides: { include_turn_number: true } },
      permission_request: { auto_approve: ["sample"] },
      path_request: [{ ...path, deny: true, subpath: "tmp" }, { ...path, deny: false, subpath: "docs" }],
    } });
    await page.goto(url);
    await page.getByRole("button", { name: "配置项目", exact: true }).click();
    await page.getByRole("button", { name: "Agent 管理", exact: true }).click();
    await page.getByRole("button", { name: "新建 Agent" }).click();
    await page.getByLabel("Agent 模板").selectOption(template_id);
    const policy = page.getByRole("region", { name: "修订配置" });
    await expect(policy).toContainText("温度 0");
    await expect(policy).toContainText("1 条正向路径申请仅作记录");
    await expect(policy).toContainText("context_policy.window");
    const create = page.getByRole("button", { name: "创建 Agent", exact: true });
    const rejected = page.waitForResponse("**/api/subject/project/project-agent-create");
    await create.click();
    expect(await (await rejected).json()).toMatchObject({
      error: "TEMPLATE_CONFIG_UNSUPPORTED", effect: "PROVIDER_REPORTED_NO_EFFECT",
    });
    await expect(page.getByText(/path_request\[\d+\].deny/)).toBeVisible();
    await expect(page.getByRole("button", { name: "按原请求重试" })).toHaveCount(0);
    await policy.getByRole("button", { name: "编辑模板最新修订" }).click();
    const editor = page.getByRole("dialog", { name: "编辑 Agent 模板" });
    await expect(editor.getByLabel("最大输出 Token 数")).toHaveValue("64");
    await editor.getByRole("button", { name: /清除无法执行的窗口/ }).click();
    await editor.getByRole("button", { name: /清除无法执行的上下文/ }).click();
    await editor.getByLabel(/从新修订移除/).check();
    await editor.getByRole("button", { name: "保存模板" }).click();
    await expect(editor).toBeHidden();
    await expect(page.getByLabel("模板修订")).toHaveValue("1");
    await policy.getByRole("button", { name: "切换到已保存的 v2" }).click();
    await expect(policy).toContainText("v2");
    const second = await post("agent-templates/get", { template_id, revision: 2 });
    expect(second).toMatchObject({ permission_request: { auto_approve: ["sample"] },
      path_request: [{ deny: false, subpath: "docs" }], model: { model_overrides: { temperature: 0, max_tokens: 64 } } });
    const created = page.waitForResponse("**/api/subject/project/project-agent-create");
    await create.click();
    const { agent_id } = await (await created).json();
    expect(await post("project/project-agent-get", { project_id, agent_id })).toMatchObject({
      template_revision: 2, core: { model_options: { temperature: 0, max_output_tokens: 64 } },
    });
    const db = new DatabaseSync(join(directory, "subject", "project.sqlite3"), { readOnly: true });
    try {
      expect(db.prepare("SELECT agent_id FROM agent_creations").all()).toEqual([{ agent_id }]);
    } finally {
      db.close();
    }
  } finally {
    if (runtime) await runtime.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
