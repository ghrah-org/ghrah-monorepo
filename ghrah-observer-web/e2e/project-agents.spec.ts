import { expect, test } from "@playwright/test";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { root, start } from "./observer-runtime.ts";

test("按指定模板修订创建 Project Agent，受管启停同步 Workspace", async ({ page, request }) => {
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
      .replace('workspace_roots = ["."]', `workspace_roots = [${JSON.stringify(directory)}]`)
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
    const config = { title: "示例模板", system_prompt: "历史提示词", abilities: [converse, end] };
    const template = await post("subject/agent-templates/create", {
      request_id: "base", config: { namespace: "test", name: "assistant", ...config },
    });
    await post("subject/agent-templates/update", {
      template_id: template.template_id, expected_revision: 1,
      config: { ...config, system_prompt: "新版提示词" },
    });

    await page.goto(runtime.url);
    await page.getByRole("button", { name: "迁移项目", exact: true }).click();
    await page.getByRole("button", { name: "Agent 管理", exact: true }).click();
    await page.getByRole("button", { name: "新建 Agent" }).click();
    await page.getByLabel("Agent 模板").selectOption(template.template_id);
    await page.getByLabel("模板修订").selectOption("1");
    await page.getByLabel("Agent 名称").fill("历史实例");
    await expect(page.getByRole("checkbox", { name: /conversation/ })).not.toBeChecked();
    await expect(page.getByRole("checkbox", { name: /end_task/ })).not.toBeChecked();
    await page.getByRole("checkbox", { name: /conversation/ }).check();
    await page.getByRole("button", { name: "创建 Agent", exact: true }).click();
    await expect(page.getByLabel("系统提示词")).toHaveValue("历史提示词");
    await expect(page.getByText("模板修订 v1")).toBeVisible();
    const rows = await project("project-agent-list", { project_id });
    expect(rows.items).toHaveLength(1);
    const agent_id = rows.items[0].agent_id;
    const scope = { project_id, agent_id };

    async function inspect(ref: typeof converse, agent = agent_id) {
      const { kind: _, ...member } = ref;
      return post("core/ability/ability-inspect", { agent_id: agent, ref: member });
    }

    expect((await inspect(converse)).allowed).toBe(true);
    expect((await inspect(end)).allowed).toBe(false);
    const blank = { project_id, request_id: "blank", name: "空能力", template_id: template.template_id,
      template_revision: 2, abilities: [] };
    const second = await project("project-agent-create", blank);
    expect(await project("project-agent-create", blank)).toEqual(second);
    expect((await inspect(converse, second.agent_id)).allowed).toBe(false);
    expect((await inspect(end, second.agent_id)).allowed).toBe(false);

    const forbidden = await request.post(`${runtime.url}/api/subject/project/project-agent-start`, {
      data: { project_id: foreign.project_id, agent_id },
    });
    expect(forbidden.status()).toBe(404);

    await page.getByRole("button", { name: "启动 Agent" }).click();
    await expect(page.getByRole("status").filter({ hasText: "运行中" })).toBeVisible();
    const detail = () => project("project-agent-get", scope);
    const first = await detail();
    expect(first.runtime.pid).toBeGreaterThan(0);
    expect(first.runtime.instance_id).toBe(first.core.instance_id);
    expect(first.workspace).toMatchObject({ current: workspace, instance_id: first.core.instance_id });
    expect((await project("project-agent-start", scope)).instance_id).toBe(first.core.instance_id);
    await page.getByLabel("展示名称").fill("重新命名的实例");
    await page.getByRole("button", { name: "保存展示" }).click();
    await expect(page.getByRole("button", { name: "重新命名的实例" })).toBeVisible();
    expect((await detail()).core.config_revision).toBe(first.core.config_revision);

    await page.getByRole("button", { name: "停止 Agent" }).click();
    await expect(page.getByRole("status").filter({ hasText: "已停止" })).toBeVisible();
    expect((await detail()).workspace.current).toBeNull();
    await page.getByLabel("系统提示词").fill("下次启动使用");
    await page.getByRole("button", { name: "保存下次启动配置" }).click();
    await expect.poll(async () => (await detail()).core.system_prompt).toBe("下次启动使用");
    await page.getByRole("button", { name: "归档 Agent" }).click();
    await expect(page.getByRole("button", { name: "恢复 Agent" })).toBeVisible();
    await expect(page.getByRole("button", { name: "启动 Agent" })).toBeHidden();
    await page.getByRole("button", { name: "恢复 Agent" }).click();
    await expect(page.getByRole("button", { name: "启动 Agent" })).toBeVisible();
    const restarted = await project("project-agent-start", scope);
    expect(restarted.instance_id).not.toBe(first.core.instance_id);
    process.kill(restarted.pid, "SIGKILL");
    await expect.poll(async () => (await detail()).runtime.phase).toBe("failed");
    expect((await detail()).workspace.instance_id).toBeNull();
    expect((await detail()).core.instance_id).toBeNull();

    const running = await project("project-agent-start", scope);
    expect(running.phase).toBe("ready");
    const corePid = runtime.services["core-abilities"]?.pid;
    expect(corePid).toBeGreaterThan(0);
    process.kill(corePid!, "SIGKILL");
    await expect.poll(async () => (await detail()).runtime.phase).toBe("failed");
    expect((await detail()).workspace.instance_id).toBeNull();
    await runtime.control("enable", "core-abilities");
    expect((await project("project-agent-start", scope)).phase).toBe("ready");
    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    expect((await detail()).workspace.current).toBeNull();
    expect((await detail()).core.instance_id).toBeNull();
    expect(await project("project-agent-create", blank)).toEqual(second);
  } finally {
    if (runtime) await runtime.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
