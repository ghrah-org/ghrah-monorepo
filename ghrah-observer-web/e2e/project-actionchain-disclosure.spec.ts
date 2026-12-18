import { templateMember } from "./template-member.ts";
import { expect, test } from "@playwright/test";
import { execFile } from "node:child_process";
import { mkdir, mkdtemp, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import { root, start, writeAgentconfManifest } from "./observer-runtime.ts";

const execute = promisify(execFile);
const conversation = { package: "ghrah.core", version: "0.1.0", member: "conversation", kind: "operation" };
const tool = { package: "ghrah.core", version: "0.1.0", member: "branch_info", kind: "operation" };

test("ActionChain 逐层显示输入、进度、持久回复和中断日志", async ({ page, request }, info) => {
  test.setTimeout(75_000);
  const directory = await mkdtemp(join(tmpdir(), "ghrah-chain-ui-"));
  const database = join(directory, "agentconf.db");
  const hold = Promise.withResolvers<void>();
  const model = createServer(async (incoming, response) => {
    try {
      let raw = "";
      for await (const chunk of incoming) raw += chunk;
      const { messages } = JSON.parse(raw);
      const last = messages.at(-1);
      let message = { content: "已核对分支。" };
      let finish_reason = "stop";
      if (last.content === "核对当前分支") {
        message = { content: "正在核对", tool_calls: [{
          id: "inspect-branch", type: "function", function: { name: "branch_info", arguments: "{}" },
        }] } as typeof message;
        finish_reason = "tool_calls";
      } else if (last.role === "tool") {
        await hold.promise;
      } else if (last.content === "触发不完整模型回执") {
        message = { content: "不完整的临时输出" };
        finish_reason = "length";
      }
      response.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify({
        choices: [{ message, finish_reason }],
        usage: { prompt_tokens: 30, completion_tokens: 8 },
      }));
    } catch {
      response.writeHead(400).end();
    }
  });
  let runtime: Awaited<ReturnType<typeof start>> | undefined;

  try {
    await new Promise<void>((resolve) => model.listen(0, "127.0.0.1", resolve));
    const address = model.address();
    if (!address || typeof address === "string") throw new Error("模型端点缺少端口");
    await execute(join(root, ".venv/bin/python"), ["-c", `
import sys
from pathlib import Path
from agentconf import AgentsConfig
with AgentsConfig(Path(sys.argv[1])) as config:
    config.create_provider("fixture", "openai", sys.argv[2])
    config.create_model_endpoint("fixture", "chain-model", "tool-model", "openai.chat_completions")
`, database, `http://127.0.0.1:${address.port}/v1`]);
    const workspace = join(directory, "workspace");
    await mkdir(workspace);
    const manifest = await writeAgentconfManifest(directory, database);
    runtime = await start(manifest, join(directory, "control.sock"), { agentconf: database });
    const url = runtime.url;
    const call = async (path: string, data: object) => {
      const response = await request.post(url + "/api/" + path, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    };
    const project = (action: string, data: object) => call("subject/project/" + action, data);
    const { project_id } = await project("project-create", { request_id: "project", name: "轨迹验收" });
    await project("workspace-attach", {
      project_id, request_id: "workspace", name: "工作区", path: workspace, expected_revision: 0,
    });
    const { template_id } = await call("subject/agent-templates/create", {
      request_id: "template",
      config: { metadata: { namespace: "e2e", name: "trace" }, model: { endpoint_name: "chain-model" }, available_members: [conversation, tool].map(templateMember) },
    });
    const { agent_id } = await project("project-agent-create", {
      project_id, request_id: "agent", name: "分支助理", template_id, template_revision: 1, abilities: [conversation, tool],
    });
    const { room_id } = await project("room-create", { project_id, request_id: "room", name: "进度核对" });
    const room = { project_id, room_id };
    const scope = { ...room, agent_id };
    const { default_branch_id } = await project("room-member-add", { ...scope, expected_revision: 0 });
    const main = { ...scope, branch_id: default_branch_id };
    const config = await project("project-agent-branch-configuration", main);
    const ref = { package: tool.package, version: tool.version, member: tool.member };
    await project("project-agent-ability-grant", { project_id, agent_id, ref });
    await project("project-agent-ability-bind", { project_id, agent_id, ref, name: "branch_info" });
    await project("project-agent-branch-configure", {
      ...main, request_id: "binding", expected_head: config.head_node_id,
      configuration: { ...config.configuration, tool_mode: "override",
        abilities: [ref], bindings: [{ name: "branch_info", ref }],
        model_options: { context_window_tokens: 16000 },
      },
    });
    await project("project-agent-start", { project_id, agent_id });
    const send = (text: string, id: string, branch_id?: string) => call("project-room/messages", {
      ...scope, text, client_request_id: id, ...(branch_id ? { branch_id } : {}),
    });
    const first = await send("核对当前分支", "first");
    expect(first.branch_head).toMatchObject({ branch_id: default_branch_id, head_node_id: expect.any(String) });
    const state = async (receipt: typeof first) => (await call("project-room/transcript", room))
      .turns.find((turn: { delivery_id: string }) => turn.delivery_id === receipt.deliveries[0].delivery_id)?.state;

    await page.setViewportSize({ width: 1440, height: 1050 });
    await page.goto(url);
    await page.getByRole("button", { name: "轨迹验收", exact: true }).click();
    await page.getByRole("button", { name: "Agent 管理", exact: true }).click();
    await page.getByRole("button", { name: "分支助理", exact: true }).click();
    const agent = page.getByRole("region", { name: "Agent 详情" });
    const overview = agent.getByRole("region", { name: "Agent 概览" });
    const chain = agent.getByRole("region", { name: "ActionChain" });
    const timeline = chain.getByRole("region", { name: "分支时间概览" });
    const turn = chain.getByRole("region", { name: "轮次详情" });
    await expect(overview.getByText(/项目 轨迹验收/)).toBeVisible();
    await expect(overview.getByText(/模板修订 v1/)).toBeVisible();
    await chain.getByRole("combobox", { name: "分支", exact: true }).selectOption(default_branch_id);
    await timeline.getByRole("button", { name: /^执行中/ }).click();
    await expect(turn.getByText("核对当前分支", { exact: true })).toBeVisible();
    await expect(turn.getByText(/工具调用 · 已完成 1 · 进行中 0/)).toBeVisible();
    await expect(turn.getByText(/已耗时/)).toBeVisible();
    await expect(turn.getByText("请求模型", { exact: true }).first()).toBeVisible();
    await expect(turn.getByRole("button", { name: "请求模型" })).toHaveCount(0);
    await expect(turn.getByText("第 2 次迭代 · 第 1 次尝试").first()).toBeVisible();
    await expect(turn.getByText("收到模型结果").first()).toBeVisible();
    await expect(turn.getByRole("button", { name: "收到模型结果" })).toHaveCount(0);
    await expect(turn.getByRole("button", { name: "工具回执 · branch_info" })).toBeVisible();
    await expect(chain.getByRole("meter", { name: "估算上下文占用百分比" })).toBeVisible();
    await turn.scrollIntoViewIfNeeded();
    await page.screenshot({ path: info.outputPath("actionchain-running-desktop.png") });

    hold.resolve();
    await expect.poll(() => state(first)).toBe("completed");
    await expect(turn.getByText("已核对分支。")).toBeVisible();
    await expect(turn.getByRole("button", { name: "工具回执 · branch_info" })).toBeHidden();
    await turn.getByText("步骤与中间输出", { exact: true }).click();
    await expect(turn.getByRole("button", { name: "工具回执 · branch_info" })).toBeVisible();

    const { items } = await project("project-agent-chain-history", main);
    const shared = items.find((item: { settlement: string }) => item.settlement === "turn_completed").node_id;
    const fork = (name: string, id: string) => project("project-agent-chain-fork", {
      ...main, name, request_id: id, node_id: shared, terminal_only: true,
    });
    const one = await fork("继续核对", "continue");
    await fork("保持原始记录", "preserve");
    await chain.getByRole("button", { name: "刷新 ActionChain" }).click();
    const common = chain.locator(`[data-node-id="${shared}"]`);
    await expect(common).toHaveCount(1);
    await expect(common.getByText("共享分支头")).toBeAttached();
    const nextMain = await send("推进原分支", "parent-next");
    await expect.poll(() => state(nextMain)).toBe("completed");
    const follow = await send("推进派生分支", "follow", one.branch_id);
    await expect.poll(() => state(follow)).toBe("completed");
    await chain.getByRole("button", { name: "刷新 ActionChain" }).click();
    const lanes = chain.getByRole("list", { name: "分支泳道" });
    await expect(lanes).toContainText("继续核对");
    await expect(lanes).toContainText("保持原始记录");
    await chain.getByText(/^轨迹分支/).click();
    await chain.getByRole("combobox", { name: "排序依据" }).selectOption("message");
    await expect(chain.getByRole("combobox", { name: "分支", exact: true })).toHaveValue(default_branch_id);
    await chain.getByRole("checkbox", { name: /保持原始记录/ }).uncheck();
    await expect(lanes).not.toContainText("保持原始记录");
    await chain.getByRole("checkbox", { name: /保持原始记录/ }).check();
    await expect(lanes).toContainText("保持原始记录");
    await chain.getByText(/^轨迹分支/).click();
    await chain.getByRole("button", { name: "定位分叉" }).click();
    await overview.evaluate((element) => element.scrollIntoView({ block: "start" }));
    await page.screenshot({ path: info.outputPath("actionchain-branches-desktop.png") });

    const failed = await send("触发不完整模型回执", "failed");
    await expect.poll(() => state(failed)).toBe("failed");
    await chain.getByRole("button", { name: "刷新 ActionChain" }).click();
    const failure = (await project("project-agent-chain-history", main)).items[0];
    expect(failure).toMatchObject({ kind: "message_adopted", settlement: "turn_failed" });
    await chain.locator('[data-node-id="' + failure.node_id + '"]').click();
    const detail = chain.getByRole("region", { name: "节点详情" });
    const logs = detail.getByRole("region", { name: "异常日志" });
    await expect(logs.getByText(/Traceback/)).toBeVisible();
    await expect(logs.getByText(/MODEL_INCOMPLETE/)).toBeVisible();
    await expect(logs.getByText(/stage=/)).toBeVisible();
    await expect(detail.getByText(failure.turn_id, { exact: true })).toBeHidden();
    await page.setViewportSize({ width: 430, height: 860 });
    await expect(detail).toBeVisible();
    expect(await chain.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    await detail.evaluate((element) => element.scrollIntoView({ block: "start" }));
    await page.screenshot({ path: info.outputPath("actionchain-failure-mobile.png") });
    await info.attach("样本标识", { contentType: "application/json", body: JSON.stringify({
      agent_id, room_id, branch_ids: [default_branch_id, one.branch_id], shared, first, failed,
    }, null, 2) });
  } finally {
    hold.resolve();
    await runtime?.stop();
    await new Promise<void>((resolve) => model.close(() => resolve()));
    await rm(directory, { recursive: true, force: true });
  }
});
