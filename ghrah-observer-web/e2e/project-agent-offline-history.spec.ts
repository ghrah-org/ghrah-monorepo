import { templateMember } from "./template-member.ts";
import { expect, test, type Page } from "@playwright/test";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { root, start } from "./observer-runtime.ts";

test("AgentManager 浏览离线 ActionChain 并管理 Room 分支", async ({ page, browser, request }) => {
  test.setTimeout(60_000);
  const directory = await mkdtemp(join(tmpdir(), "ghrah-agent-offline-history-"));
  const manifest = join(directory, "test.toml");
  let runtime: Awaited<ReturnType<typeof start>> | undefined;
  try {
    const workspace = join(directory, "workspace");
    await mkdir(workspace);
    const source = await readFile(join(root, "examples/subject-abilities.toml"), "utf8");
    await writeFile(manifest, source.replaceAll("../ghrah-", root + "ghrah-")
      .replace('".ghrah-data/subject-project"', JSON.stringify(join(directory, "subject")))
      .replace('".ghrah-data/core-management"', JSON.stringify(join(directory, "core")))
      .replace('".ghrah-data/abilities"', JSON.stringify(join(directory, "installed")))
      + '\n[settings.project-agent-runtime]\nmodel_mode = "offline"\n');
    runtime = await start(manifest, join(directory, "control.sock"));
    const url = runtime.url;

    async function call(action: string, data: object) {
      const response = await request.post(`${url}/api/${action}`, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }
    const project = (action: string, data: object) => call(`subject/project/${action}`, data);
    const { project_id } = await project("project-create", {
      request_id: "project", name: "离线轨迹项目",
    });
    await project("workspace-attach", {
      project_id, request_id: "workspace", name: "工作区", path: workspace, expected_revision: 0,
    });
    const conversation = {
      package: "ghrah.core", version: "0.1.0", member: "conversation", kind: "operation",
    };
    const template = await call("subject/agent-templates/create", {
      request_id: "template", config: { metadata: { namespace: "history", name: "worker" }, available_members: [conversation].map(templateMember) },
    });
    const { agent_id } = await project("project-agent-create", {
      project_id, request_id: "agent", name: "历史协作者", template_id: template.template_id,
      template_revision: 1, abilities: [conversation],
    });
    const identity = { project_id, agent_id };
    const { room_id } = await project("room-create", { project_id, request_id: "room", name: "运行记录" });
    const { default_branch_id } = await project("room-member-add", { ...identity, room_id, expected_revision: 0 });
    const firstRun = await project("project-agent-start", identity);
    const readAgent = () => project("project-agent-get", identity);
    async function send(text: string) {
      const { deliveries: [delivery] } = await call("project-room/messages", {
        ...identity, room_id, text, client_request_id: crypto.randomUUID(),
      });
      const read = async () => (await call("project-room/transcript", { project_id, room_id }))
        .turns.find((turn: { delivery_id: string }) => turn.delivery_id === delivery.delivery_id);
      await expect.poll(read).toMatchObject({ state: "completed", turn_id: expect.any(String) });
      return (await read()).turn_id as string;
    }
    const firstTurn = await send("停止前执行");
    const scope = { ...identity, room_id, branch_id: default_branch_id };
    const { items: [main] } = await project("project-agent-chain-branches", scope);

    async function openHistory(view: Page) {
      await view.goto(url);
      await view.getByRole("button", { name: "离线轨迹项目", exact: true }).click();
      await view.getByRole("button", { name: "Agent 管理", exact: true }).click();
      await view.getByRole("button", { name: "历史协作者", exact: true }).click();
      const agent = view.getByRole("region", { name: "Agent 详情" });
      await agent.getByRole("combobox", { name: "分支", exact: true }).selectOption(main.branch_id);
      return agent;
    }

    const agent = await openHistory(page);
    const canvas = agent.getByRole("group", { name: "ActionChain 画布" });
    const firstNode = canvas.getByRole("button", { name: "模型回执", exact: true });
    await firstNode.click();
    const nodeDetail = agent.getByRole("region", { name: "节点详情" });
    await expect(nodeDetail.getByText(firstTurn, { exact: true })).toBeHidden();
    await nodeDetail.getByText("诊断详情", { exact: true }).click();
    await expect(nodeDetail.getByText(firstTurn, { exact: true })).toBeVisible();
    await agent.getByRole("button", { name: "停止 Agent", exact: true }).click();
    await expect(agent.getByText("期望状态 · 保持停止", { exact: true })).toBeVisible();
    await expect(firstNode).toHaveAttribute("aria-pressed", "true");
    await expect(nodeDetail.getByText(firstTurn, { exact: true })).toBeVisible();

    const coldContext = await browser.newContext();
    try {
      const cold = await coldContext.newPage();
      await cold.route("**/project-agent-chain-history", (route) => route.continue({
        postData: JSON.stringify({ ...route.request().postDataJSON(), limit: 2 }),
      }));
      const offline = await openHistory(cold);
      await expect(offline.getByRole("button", { name: "启动 Agent", exact: true })).toBeVisible();
      const history = offline.getByRole("region", { name: "ActionChain" });
      await expect(offline.getByRole("combobox", { name: "分支", exact: true }).locator("option:checked")).toHaveText("main");
      await history.getByRole("button", { name: "模型回执", exact: true }).click();
      await history.getByText("诊断详情", { exact: true }).click();
      await expect(history.getByRole("region", { name: "节点详情" })
        .getByText(firstTurn, { exact: true })).toBeVisible();
      await history.getByRole("button", { name: "加载更早节点" }).click();
      await expect(history.getByRole("button", { name: "Agent 起点", exact: true })).toBeAttached();
      await expect(history.getByRole("button", { name: "请求模型", exact: true })).toHaveCount(0);
      expect((await readAgent()).runtime).toMatchObject({
        phase: "disabled", desired_state: "stopped", instance_id: null,
      });
    } finally {
      await coldContext.close();
    }

    const restarted = await project("project-agent-start", identity);
    expect(restarted.instance_id).not.toBe(firstRun.instance_id);
    const secondTurn = await send("重新启动后执行");
    const chain = agent.getByRole("region", { name: "ActionChain" });
    await chain.getByRole("button", { name: "刷新 ActionChain" }).click();
    const completed = canvas.getByRole("button", { name: "模型回执", exact: true });
    await expect(completed).toHaveCount(2);
    await completed.last().click();
    await nodeDetail.getByText("诊断详情", { exact: true }).click();
    await expect(nodeDetail.getByText(secondTurn, { exact: true })).toBeVisible();

    const configuration = agent.getByRole("region", { name: "分支配置" });
    const prompt = configuration.getByRole("textbox", { name: "分支系统提示词" });
    const head = configuration.locator("code");
    const branch = { ...scope, branch_id: main.branch_id };
    const baseline = await project("project-agent-branch-configuration", branch);
    await expect(head).toHaveText(baseline.head_node_id);
    const concurrent = await project("project-agent-branch-configure", {
      ...branch, request_id: "concurrent-config", expected_head: baseline.head_node_id,
      configuration: { ...baseline.configuration, system_prompt: "另一窗口更新的提示词" },
    });
    await prompt.fill("基于上一个 Head 的修改");
    await configuration.getByRole("button", { name: "保存分支配置" }).click();
    await expect(configuration.getByRole("alert")).toHaveText("分支已新增节点，请刷新分支配置后重试。");
    await expect(prompt).toHaveValue("基于上一个 Head 的修改");
    await configuration.getByRole("button", { name: "刷新分支配置" }).click();
    await expect(head).toHaveText(concurrent.head_node_id);
    await expect(prompt).toHaveValue("另一窗口更新的提示词");

    await canvas.getByRole("button", { name: "模型回执", exact: true }).first().click();
    await chain.getByLabel("分支名称", { exact: true }).fill("历史结尾分支");
    await chain.getByRole("button", { name: "从轮次结尾派生" }).click();
    const picker = chain.getByRole("combobox", { name: "分支", exact: true });
    await expect(picker.locator("option:checked")).toHaveText("历史结尾分支");
    const forkId = await picker.inputValue();
    await expect(chain.getByRole("list", { name: "分支泳道" })).toContainText("历史结尾分支");
    await expect(chain.getByRole("list", { name: "分支轮次" }).getByRole("button", { name: /^已完成/ })).toHaveCount(1);
    await expect(canvas.getByRole("button", { name: "模型回执", exact: true })).toHaveCount(2);
    await chain.getByRole("button", { name: "设为 Room 默认分支" }).click();
    await expect(chain.getByText("Room 默认分支 · 历史结尾分支")).toBeVisible();
    const delivered = await call("project-room/messages", {
      ...identity, room_id, text: "验证默认分支投递", client_request_id: "branch-default",
    });
    expect(delivered.deliveries[0].branch_id).toBe(forkId);
    expect(delivered.branch_head).toEqual({ branch_id: forkId, head_node_id: expect.any(String) });
    await expect.poll(async () => (await call("project-room/transcript", { project_id, room_id }))
      .turns.find((turn: { delivery_id: string }) => turn.delivery_id === delivered.deliveries[0].delivery_id)?.state).toBe("completed");

    await chain.getByText("分支操作", { exact: true }).click();
    await chain.getByRole("button", { name: "重命名分支" }).click();
    await chain.getByLabel("新的分支名称").fill("已更名的分支");
    await chain.getByRole("button", { name: "保存分支名称" }).click();
    await expect(picker.locator("option:checked")).toHaveText("已更名的分支");
    await expect(chain.getByRole("button", { name: "归档分支", exact: true })).toBeDisabled();
    await picker.selectOption(main.branch_id);
    await chain.getByRole("button", { name: "设为 Room 默认分支" }).click();
    await expect(chain.getByText("Room 默认分支 · main")).toBeVisible();
    await picker.selectOption(forkId);
    await chain.getByRole("button", { name: "归档分支", exact: true }).click();
    await chain.getByRole("button", { name: "确认归档分支" }).click();
    await expect(picker.locator("option:checked")).toHaveText("已更名的分支 · 已归档");
    const rejected = await request.post(url + "/api/project-room/messages", { data: {
      ...identity, room_id, branch_id: forkId, text: "归档后消息", client_request_id: "branch-archived",
    } });
    expect(rejected.status()).toBe(409);
    await picker.selectOption(main.branch_id);

    for (const width of [1600, 1024]) {
      await page.setViewportSize({ width, height: 900 });
      for (const fontSize of ["100%", "110%"]) {
        await page.evaluate((size) => { document.documentElement.style.fontSize = size; }, fontSize);
        await expect(prompt).toBeVisible();
        expect(await prompt.evaluate((input) => {
          const block = input.closest(".project-agent-block")!;
          return input.getBoundingClientRect().height >= 120 && block.scrollWidth <= block.clientWidth;
        })).toBe(true);
      }
    }

    await configuration.getByLabel("上下文窗口覆盖（Token）").fill("1050000");
    await configuration.getByLabel("输出上限覆盖（Token）").fill("128000");
    await configuration.getByLabel("摘要模型", { exact: true }).fill("summary-model");
    await configuration.getByLabel("摘要输出上限（Token）").fill("4096");
    const threshold = configuration.getByLabel("自动压缩阈值（%）");
    await threshold.fill("101");
    await configuration.getByLabel("摘要触发时机").selectOption("manual");
    await expect(threshold).toHaveValue("");
    await configuration.getByLabel("摘要触发时机").selectOption("auto");
    await threshold.fill("77");
    await configuration.getByLabel("单项答复与工具内容折叠比例（%）").fill("7");
    await configuration.getByLabel("摘要触发时机").selectOption("manual");
    await expect(configuration.getByLabel("自动压缩阈值（%）")).toBeHidden();
    await configuration.getByLabel("摘要触发时机").selectOption("overflow");
    await configuration.getByLabel("模型步骤超时（秒，-1 为不限时）").fill("75");
    const advanced = configuration.getByText("高级采样设置", { exact: true });
    await expect(configuration.getByLabel("温度", { exact: true })).toBeHidden();
    await advanced.click();
    await configuration.getByLabel("温度", { exact: true }).fill("0.4");
    await configuration.getByRole("button", { name: "保存分支配置" }).click();
    await expect.poll(async () => (
      await project("project-agent-branch-configuration", branch)
    ).configuration).toMatchObject({
      communication_timeout: 75,
      model_options: {
        context_window_tokens: 1_050_000, max_output_tokens: 128_000, temperature: 0.4,
        compaction_model_endpoint: "summary-model", compaction_max_output_tokens: 4096,
        compaction_mode: "overflow", compaction_threshold: 77, payload_fold_percent: 7,
      },
    });

    await expect(canvas.getByRole("button", { name: "请求模型", exact: true })).toHaveCount(0);
    await canvas.getByRole("button", { name: "模型回执", exact: true }).first().click();
    await expect(nodeDetail.getByText(/^收到：/)).toBeVisible();
    await expect(nodeDetail.getByText(/轮次可见用量/)).toBeHidden();
    await nodeDetail.getByText("诊断详情", { exact: true }).click();
    await expect(nodeDetail.getByText(/轮次可见用量/)).toBeVisible();
    await chain.getByLabel("分支名称", { exact: true }).fill("模型回执分支");
    await chain.getByRole("button", { name: "从轮次结尾派生" }).click();
    await expect(picker.locator("option:checked")).toHaveText("模型回执分支");
    await expect(chain.getByText(/分支可见用量/)).toBeVisible();
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
