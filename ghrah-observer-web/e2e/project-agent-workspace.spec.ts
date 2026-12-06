import { expect, test } from "@playwright/test";
import { appendFile, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { start, writeAgentconfManifest } from "./observer-runtime.ts";

test("Agent 详情按修订保存工作目录与路径授权，并拒绝越权", async ({ page, request }) => {
  test.setTimeout(45_000);
  const directory = await mkdtemp(join(tmpdir(), "ghrah-agent-workspace-"));
  const root = join(directory, "workspace");
  const output = join(root, "output");
  const privatePath = join(root, "private");
  let runtime;
  try {
    await mkdir(output, { recursive: true });
    await mkdir(privatePath);
    const manifest = await writeAgentconfManifest(directory, join(directory, "agentconf.db"));
    await appendFile(manifest, 'model_mode = "offline"\n');
    runtime = await start(manifest, join(directory, "control.sock"));

    function route(name: string) {
      return `${runtime!.url}/api/subject/project/${name}`;
    }

    async function post(url: string, data: object) {
      const response = await request.post(url, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }

    const project = await post(route("project-create"), { name: "源项目", request_id: "source" });
    const other = await post(route("project-create"), { name: "外部项目", request_id: "other" });
    const { project_id } = project;
    const mount = await post(route("workspace-attach"), {
      project_id, request_id: "workspace", expected_revision: 0, name: "默认工作区", path: root,
    });
    await post(route("workspace-attach"), {
      project_id: other.project_id, request_id: "workspace", expected_revision: 0,
      name: "私有目录", path: privatePath,
    });
    const template = await post(`${runtime.url}/api/subject/agent-templates/create`, {
      request_id: "template", config: { namespace: "test", name: "workspace" },
    });
    const agent = await post(route("project-agent-create"), {
      project_id, request_id: "agent", name: "路径助手", template_id: template.template_id,
      template_revision: 1, abilities: [],
    });
    const scope = { project_id, agent_id: agent.agent_id };
    const config = () => post(route("workspace-agent-get"), scope);

    const detail = page.getByRole("region", { name: "Agent 详情" });
    async function openAgentWorkspace() {
      await page.goto(runtime!.url);
      await page.getByRole("button", { name: "源项目", exact: true }).click();
      await page.getByRole("button", { name: "Agent 管理", exact: true }).click();
      await page.getByRole("button", { name: "路径助手" }).click();
      await detail.getByText("路径授权", { exact: true }).click();
    }
    await openAgentWorkspace();
    await expect(detail.getByText("项目默认 Workspace 默认工作区")).toBeVisible();
    await expect(detail.getByText("当前工作目录 未绑定")).toBeVisible();
    await detail.getByLabel("授权 Workspace").selectOption(mount.workspace_id);
    await detail.getByLabel("授权子路径").fill("output");
    await detail.getByRole("button", { name: "加入授权草稿" }).click();

    await post(route("workspace-update"), {
      project_id, workspace_id: mount.workspace_id, name: "更新后的工作区", expected_revision: mount.revision,
    });
    const save = detail.getByRole("button", { name: "保存路径授权", exact: true });
    await save.click();
    await expect(detail.getByText("记录已变化，已尝试刷新，请确认后再提交。")).toBeVisible();
    await expect(detail.getByText("项目默认 Workspace 更新后的工作区")).toBeVisible();
    await expect(detail.getByText("待保存：只读")).toBeVisible();
    expect((await config()).read_roots).toEqual([]);
    await save.click();
    await expect(detail.getByText("已保存：只读")).toBeVisible();
    expect(await config()).toMatchObject({ read_roots: [output], write_roots: [] });

    await detail.getByRole("button", { name: "改为读写" }).click();
    await save.click();
    await expect(detail.getByText("已保存：读写")).toBeVisible();
    expect(await config()).toMatchObject({ read_roots: [output], write_roots: [output] });

    const active = await post(route("project-agent-start"), scope);
    expect(active.phase).toBe("ready");
    await detail.getByLabel("工作目录 Workspace").selectOption(mount.workspace_id);
    await detail.getByLabel("工作目录子路径").fill("output");
    await detail.getByRole("button", { name: "保存工作目录" }).click();
    await expect(detail.getByText(`下次启动工作目录 ${output}`, { exact: true })).toBeVisible();
    await expect(detail.getByText(`当前工作目录 ${root}`, { exact: true })).toBeVisible();
    await post(route("project-agent-stop"), scope);
    await post(route("project-agent-start"), scope);
    await expect(detail.getByText(`当前工作目录 ${output}`, { exact: true })).toBeVisible();

    await detail.getByRole("button", { name: "撤销授权" }).click();
    await save.click();
    await expect(detail.getByText("暂无显式路径授权。")).toBeVisible();
    const current = await config();
    expect(current).toMatchObject({ read_roots: [], write_roots: [], current: output });

    const write = { ...scope, expected_revision: current.revision, override: null, write_roots: [] };
    for (const path of [privatePath, root, join(directory, "subject")]) {
      const denied = await request.post(route("workspace-agent-configure"), {
        data: { ...write, read_roots: [path] },
      });
      expect(denied.status(), await denied.text()).toBe(403);
    }
    const foreign = await request.post(route("workspace-agent-get"), {
      data: { ...scope, project_id: other.project_id },
    });
    expect(foreign.status()).toBe(404);
    const crossOrigin = await request.post(route("workspace-agent-configure"), {
      data: { ...write, read_roots: [output] }, headers: { Origin: "https://other.invalid" },
    });
    expect(crossOrigin.status()).toBe(403);

    const archived = await post(route("project-agent-archive"), {
      ...scope, expected_revision: agent.revision, archived: true,
    });
    const archivedWrite = await request.post(route("workspace-agent-configure"), {
      data: { ...write, read_roots: [output] },
    });
    expect(archivedWrite.ok()).toBe(false);
    await expect(save).toBeHidden();
    expect(await config()).toMatchObject({ revision: current.revision, read_roots: [], write_roots: [] });

    await post(route("project-agent-archive"), { ...scope, expected_revision: archived.revision, archived: false });
    await runtime.stop();
    runtime = undefined;
    const source = await readFile(manifest, "utf8");
    await writeFile(manifest, source.replace('"workspace_agent_get", "workspace_agent_configure",', '"workspace_agent_get",'));
    runtime = await start(manifest, join(directory, "control.sock"));
    await openAgentWorkspace();
    await expect(detail.getByText("项目默认 Workspace 更新后的工作区")).toBeVisible();
    await expect(save).toBeHidden();
    const refused = await request.post(route("workspace-agent-configure"), {
      data: { ...write, read_roots: [output] },
    });
    expect(refused.status()).toBe(404);
  } finally {
    if (runtime) await runtime.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
