import { expect, test } from "@playwright/test";
import { execFile } from "node:child_process";
import { mkdir, mkdtemp, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import { root, start, writeAgentconfManifest } from "./observer-runtime.ts";

const execute = promisify(execFile);
const conversation = {
  package: "ghrah.core", version: "0.1.0", member: "conversation", kind: "operation",
};
const sessionInfo = { package: "ghrah.core", version: "0.1.0", member: "session_info" };

test("正式 Room 轮次卡按调用顺序显示工具回执，重启后保留状态", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-room-tools-"));
  const socket = join(directory, "control.sock");
  const database = join(directory, "agentconf.db");
  let finishReply = () => {};
  const holdReply = new Promise<void>((resolve) => { finishReply = resolve; });
  const model = createServer(async (incoming, response) => {
    try {
      let raw = "";
      for await (const chunk of incoming) raw += chunk;
      const body = JSON.parse(raw);
      let message;
      if (body.messages.at(-1).role === "tool") {
        await holdReply;
        message = { content: "会话已核对" };
      } else {
        message = {
          content: null,
          tool_calls: [
            { id: "allowed", type: "function", function: { name: "session_info", arguments: "{}" } },
            { id: "invalid", type: "function", function: { name: "session_info", arguments: '{"session_id":"invalid"}' } },
          ],
        };
      }
      response.writeHead(200, { "Content-Type": "application/json" })
        .end(JSON.stringify({ choices: [{ message }] }));
    } catch {
      response.writeHead(400).end();
    }
  });
  let runtime: Awaited<ReturnType<typeof start>> | undefined;

  try {
    await new Promise<void>((resolve, reject) => {
      model.once("error", reject);
      model.listen(0, "127.0.0.1", resolve);
    });
    const address = model.address();
    if (!address || typeof address === "string") throw new Error("模型测试端点缺少端口");
    await execute(join(root, ".venv/bin/python"), ["-c", `
import sys
from pathlib import Path
from agentconf import AgentsConfig
with AgentsConfig(Path(sys.argv[1])) as config:
    config.create_provider("browser", "openai", sys.argv[2])
    config.create_model_endpoint("browser", "tools", "test-tools", "openai.chat_completions")
`, database, `http://127.0.0.1:${address.port}/v1`]);
    const workspace = join(directory, "workspace");
    await mkdir(workspace);
    const manifest = await writeAgentconfManifest(directory, database);
    runtime = await start(manifest, socket);

    async function call(path: string, data: object) {
      const response = await request.post(`${runtime!.url}/api/${path}`, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }

    const project = (action: string, data: object) => call(`subject/project/${action}`, data);
    const { project_id } = await project("project-create", { request_id: "project", name: "工具项目" });
    await project("workspace-attach", {
      project_id, request_id: "workspace", name: "工作区", path: workspace, expected_revision: 0,
    });
    const { template_id } = await call("subject/agent-templates/create", {
      request_id: "template",
      config: { namespace: "e2e", name: "tools", endpoint_name: "tools", abilities: [conversation] },
    });
    const { agent_id } = await project("project-agent-create", {
      project_id, request_id: "agent", name: "工具协作者", template_id,
      template_revision: 1, abilities: [conversation],
    });
    const agent = { project_id, agent_id };
    const { room_id } = await project("room-create", { project_id, request_id: "room", name: "调用记录" });
    const { session_id } = await project("room-member-add", { ...agent, room_id, expected_revision: 0 });
    await project("project-agent-ability-grant", { ...agent, ref: sessionInfo });
    await project("project-agent-ability-bind", { ...agent, ref: sessionInfo, name: "session_info" });
    const scope = { ...agent, session_id };
    const { items: [branch] } = await project("project-agent-chain-branches", scope);
    const branchScope = { ...scope, branch_id: branch.branch_id };
    const baseline = await project("project-agent-branch-configuration", branchScope);
    await project("project-agent-branch-configure", {
      ...branchScope,
      request_id: "tools",
      expected_head: baseline.head_node_id,
      configuration: {
        ...baseline.configuration, abilities: [sessionInfo],
        bindings: [{ name: "session_info", ref: sessionInfo }],
      },
    });
    await project("project-agent-start", agent);
    const { deliveries: [{ turn_id }] } = await call("project-room/messages", {
      ...agent, room_id, client_request_id: "inspect", text: "请核对会话",
    });

    await page.goto(runtime.url);
    await page.getByRole("button", { name: "工具项目", exact: true }).click();
    await page.getByRole("region", { name: "Room 导航" }).locator(".room-list-row")
      .filter({ hasText: "调用记录" }).click();
    const card = page.locator(`[data-turn-id="${turn_id}"]`);
    await card.getByRole("button", { name: "展开 工具协作者 的轮次步骤" }).click();
    await expect(card).toHaveAttribute("data-status", "open");
    const tools = card.locator("[data-turn-node]");
    await expect(tools.locator(".node-title")).toHaveText(["session_info", "session_info"]);
    await expect(tools.nth(0)).toHaveAttribute("data-status", "completed");
    await expect(tools.nth(1)).toHaveAttribute("data-status", "failed");
    await expect(tools.nth(1)).toContainText("工具参数无效");
    finishReply();
    await expect(card).toHaveAttribute("data-status", "closed");
    await expect(card.locator(".tc-reply")).toContainText("会话已核对");
    await card.getByRole("button", { name: "收起 工具协作者 的轮次步骤" }).click();

    const location = new URL(page.url());
    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    await page.goto(new URL(location.pathname + location.search, runtime.url).href);
    await card.getByRole("button", { name: "展开 工具协作者 的轮次步骤" }).click();
    await expect(tools.nth(0)).toHaveAttribute("data-status", "completed");
    await expect(tools.nth(1)).toHaveAttribute("data-status", "failed");
  } finally {
    finishReply();
    await runtime?.stop();
    await new Promise<void>((resolve) => model.close(() => resolve()));
    await rm(directory, { recursive: true, force: true });
  }
});
