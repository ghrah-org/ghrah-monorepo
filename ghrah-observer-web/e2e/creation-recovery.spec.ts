import { expect, test } from "@playwright/test";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { start, writeAgentconfManifest } from "./observer-runtime.ts";

test("创建已提交但连接中断，桌面可核对结果，普通页只在用户确认后按原编号对账", async ({ page, context, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-confirm-"));
  let runtime;
  try {
    const database = join(directory, "agentconf.db");
    const manifest = await writeAgentconfManifest(directory, database);
    runtime = await start(manifest, join(directory, "control.sock"), { agentconf: database });
    const url = runtime.url;
    async function post(path: string, data: object) {
      const result = await request.post(url + "/api/subject/" + path, { data });
      expect(result.ok(), await result.text()).toBe(true);
      return result.json();
    }
    const { project_id } = await post("project/project-create", { request_id: "project", name: "回执验证" });
    const { template_id } = await post("agent-templates/create", {
      request_id: "profile", config: { metadata: { namespace: "check", name: "assistant" },
        prompt: { system_prompt: "保留原修订" }, available_members: [] },
    });
    await post("agent-templates/update", {
      template_id, expected_revision: 1, config: { prompt: { system_prompt: "新修订" } },
    });

    const desktop = await context.newPage();
    await desktop.goto(url + "/desktop");
    await desktop.getByRole("navigation", { name: "Dock" }).getByRole("button", { name: "Subject", exact: true }).click();
    const attempts: object[] = [];
    let committed: string | undefined;
    await page.route("**/api/subject/project/project-agent-create", async route => {
      attempts.push(route.request().postDataJSON());
      if (attempts.length !== 1) return route.continue();
      const receipt = await route.fetch({ maxRetries: 0 });
      expect(receipt.ok(), await receipt.text()).toBe(true);
      committed = (await receipt.json()).agent_id;
      await route.abort("connectionclosed");
    });
    await page.goto(url);
    await page.getByRole("button", { name: "回执验证", exact: true }).click();
    await page.getByRole("button", { name: "Agent 管理", exact: true }).click();
    await page.getByRole("button", { name: "新建 Agent" }).click();
    await page.getByLabel("Agent 模板").selectOption(template_id);
    await page.getByLabel("模板修订").selectOption("1");
    await page.getByLabel("Agent 名称").fill("待核对实例");
    const create = page.getByRole("button", { name: "创建 Agent", exact: true });
    await create.click();
    await expect(page.getByRole("alert").filter({ hasText: "创建结果待确认" })).toBeVisible();
    await expect(page.getByLabel("Agent 名称")).toHaveValue("待核对实例");
    await desktop.getByRole("button", { name: "回执验证", exact: true }).click();
    await desktop.getByRole("button", { name: "Agent 管理", exact: true }).click();
    await expect(desktop.getByRole("list", { name: "项目 Agent" })).toContainText("待核对实例");
    expect(attempts).toHaveLength(1);
    expect(attempts[0]).toMatchObject({ project_id, template_id, template_revision: 1, request_id: expect.any(String) });
    await page.getByRole("button", { name: "按原请求重试", exact: true }).click();
    await expect(page.getByRole("textbox", { name: "分支系统提示词", exact: true })).toHaveValue("保留原修订");
    expect(attempts).toEqual([attempts[0], attempts[0]]);
    const rows = await post("project/project-agent-list", { project_id });
    expect(rows.items).toHaveLength(1);
    expect(rows.items[0].agent_id).toBe(committed);
    await desktop.close();
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
