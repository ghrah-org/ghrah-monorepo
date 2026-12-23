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
const conversation = {
  package: "ghrah.core", version: "0.1.0", member: "conversation", kind: "operation",
};

test("正式 Project Room 真实发送、展示 RoomCard，并在刷新和运行时重启后回读", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-project-chat-"));
  const socket = join(directory, "control.sock");
  const database = join(directory, "agentconf.db");
  const prompts: unknown[] = [];
  const secondRoomPrompt = "另室首轮提示\n" + "x".repeat(18_000);
  const firstReply = ["收到项目消息", "**已完成实际执行**",
    "### 消息流标题", "1. 列表第一项\n2. 列表第二项",
    ...Array.from({ length: 24 }, (_, index) => `用于验证阅读位置的回复段落 ${index + 1}`),
  ].join("\n\n");
  let releaseReply = () => {};
  const release = new Promise<void>((resolve) => { releaseReply = resolve; });
  const stopText = "从 Agent 管理器停止这一轮";
  const heldForStop = Promise.withResolvers<void>();
  const model = createServer(async (incoming, response) => {
    if (incoming.method !== "POST" || incoming.url !== "/v1/chat/completions") {
      response.writeHead(404).end();
      return;
    }
    try {
      let raw = "";
      for await (const chunk of incoming) raw += chunk;
      const input = JSON.parse(raw);
      prompts.push(input);
      await release;
      if (input.messages?.at(-1)?.content === stopText) await heldForStop.promise;
      const summarizing = input.messages?.[0]?.content?.startsWith("压缩以下已完成的对话");
      response.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify({
        choices: [{ message: { content: summarizing ? "另一间 Room 摘要" : prompts.length === 1
          ? firstReply : "另一间 Room 的回复" } }],
        usage: prompts.length === 1 ? {
          prompt_tokens: 20, completion_tokens: 6, prompt_tokens_details: { cached_tokens: 3 },
        } : undefined,
      }));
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
    config.create_provider("browser-provider", "openai", sys.argv[2])
    config.create_model_endpoint("browser-provider", "room-model", "test-model", "openai.chat_completions")
    config.create_model_endpoint("browser-provider", "另室未来端点", "second-model", "openai.chat_completions")
`, database, `http://127.0.0.1:${address.port}/v1`]);

    const workspace = join(directory, "workspace");
    await mkdir(workspace);
    const manifest = await writeAgentconfManifest(directory, database);
    runtime = await start(manifest, socket);

    function post(path: string, data: object) {
      return request.post(`${runtime!.url}/api/${path}`, { data });
    }

    async function call(path: string, data: object) {
      const response = await post(path, data);
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }

    const { project_id } = await call("subject/project/project-create", {
      request_id: "project", name: "正式项目",
    });
    const foreign = await call("subject/project/project-create", {
      request_id: "foreign", name: "另一个项目",
    });
    await call("subject/project/workspace-attach", {
      project_id, request_id: "workspace", name: "工作区", path: workspace, expected_revision: 0,
    });
    const template = await call("subject/agent-templates/create", {
      request_id: "template",
      config: {
        metadata: { namespace: "e2e", name: "room" }, model: { endpoint_name: "room-model" },
        prompt: { system_prompt: "项目交谈" }, available_members: [templateMember(conversation)],
      },
    });
    const agent = await call("subject/project/project-agent-create", {
      project_id, request_id: "agent", name: "项目协作者", template_id: template.template_id,
      template_revision: 1, abilities: [conversation],
    });
    const { agent_id } = agent;
    const { room_id } = await call("subject/project/room-create", {
      project_id, request_id: "room", name: "工作讨论",
    });
    const scope = { project_id, room_id };
    // 直接核对 HTTP 字节解码后的结果，避免由界面丢弃多余字段掩盖服务端泄露。
    await execute(join(root, ".venv/bin/python"), ["-c", `
import sqlite3, sys
from contextlib import closing
with closing(sqlite3.connect(sys.argv[1])) as db:
    db.execute("ALTER TABLE rooms ADD COLUMN private_probe TEXT DEFAULT 'internal-room-value'")
`, join(directory, "subject", "project.sqlite3")]);
    for (const [action, args] of [
      ["room-get", scope], ["room-list", { project_id }],
    ] as const) {
      const value = await call("subject/project/" + action, { ...args, include_member_summary: true });
      expect(JSON.stringify(value)).not.toMatch(/private_probe|internal-room-value/);
    }
    const secondRoom = await call("subject/project/room-create", {
      project_id, request_id: "second", name: "另室复盘",
    });
    const directoryPath = "subject/project/project-agent-branch-directory";
    const initial = (await call(directoryPath, { project_id, agent_id })).items;
    expect(initial).toMatchObject([{ name: "main", head_node_id: expect.any(String) }]);
    const member = await call("subject/project/room-member-add", { ...scope, agent_id, expected_revision: 0 });
    expect(member.default_branch_id).toBe(initial[0].branch_id);
    expect((await call(directoryPath, { project_id, agent_id })).items).toEqual(initial);
    const secondTarget = await call("subject/project/project-agent-branch-create", {
      project_id, agent_id, name: "另室复盘", request_id: "prepare-second-branch",
    });
    const secondMember = await call("subject/project/room-member-add", {
      project_id, room_id: secondRoom.room_id, agent_id, expected_revision: 0,
      branch_id: secondTarget.branch_id,
    });
    expect(secondMember.default_branch_id).toBe(secondTarget.branch_id);
    const started = await call("subject/project/project-agent-start", { project_id, agent_id });
    expect(started.phase).toBe("ready");

    const external = { ...scope, project_id: foreign.project_id };
    expect((await post("project-room/transcript", external)).status()).toBe(404);
    expect((await post("project-room/transcript/archive", external)).status()).toBe(404);
    expect((await post("subject/project/project-agent-usage", { ...external, agent_id })).status()).toBe(404);
    const sessionScope = { project_id, agent_id };
    const transcriptPath = "subject/project/project-agent-branch-transcript";
    const readBranches = () => call(directoryPath, sessionScope);
    const firstBranch = { ...sessionScope, room_id, branch_id: member.default_branch_id };
    const secondBranch = {
      ...sessionScope, room_id: secondRoom.room_id, branch_id: secondMember.default_branch_id,
    };
    const readBranch = (branch: typeof firstBranch) => call(transcriptPath, branch);
    const chainPath = (action: string) => `subject/project/project-agent-chain-${action}`;
    const firstChain = { ...sessionScope, room_id };
    const secondChain = { ...sessionScope, room_id: secondRoom.room_id };
    const initialBranches = (await call(chainPath("branches"), firstChain)).items;
    expect(initialBranches).toEqual((await call(chainPath("branches"), secondChain)).items);
    expect(initialBranches.map((branch: { branch_id: string }) => branch.branch_id).sort()).toEqual(
      [firstBranch.branch_id, secondBranch.branch_id].sort(),
    );
    expect((await post(chainPath("branches"), { ...firstChain, project_id: foreign.project_id })).status()).toBe(404);
    expect((await post(chainPath("branches"), { ...firstChain, session_id: member.default_branch_id })).status()).toBe(400);
    expect((await readBranches()).room_deliveries).toEqual(expect.arrayContaining([
      expect.objectContaining({ room_id, default_branch_id: firstBranch.branch_id }),
      expect.objectContaining({ room_id: secondRoom.room_id, default_branch_id: secondBranch.branch_id }),
    ]));
    expect((await post(directoryPath, { ...sessionScope, project_id: foreign.project_id })).status()).toBe(404);
    expect((await post(transcriptPath, { ...firstBranch, project_id: foreign.project_id })).status()).toBe(404);
    expect((await post(transcriptPath, { ...firstBranch, branch_id: "f".repeat(32) })).status()).toBe(404);
    expect((await call(transcriptPath, { ...firstBranch, room_id: secondRoom.room_id })).turns).toEqual([]);
    expect((await post("subject/project/project-agent-sessions", sessionScope)).status()).toBe(404);
    expect((await post("subject/project/project-agent-session-history", {
      ...sessionScope, session_id: member.default_branch_id,
    })).status()).toBe(404);
    expect((await post("project-room/messages", {
      ...external, agent_id, client_request_id: "foreign-post", text: "跨项目投递",
    })).status()).toBe(404);
    expect((await post("project-room/messages", { ...scope, agent_id, session_id: member.default_branch_id,
      client_request_id: "forged", text: "由客户端伪造会话" })).status()).toBe(400);
    expect((await call("project-room/transcript", scope)).turns).toEqual([]);

    await page.setViewportSize({ width: 1600, height: 760 });
    await page.emulateMedia({ colorScheme: "light" });
    const submittedTexts: string[] = [];
    page.on("request", (outgoing) => {
      if (outgoing.url().endsWith("/project-room/messages")) submittedTexts.push(outgoing.postDataJSON().text);
    });
    await page.goto(runtime.url);
    await page.getByRole("button", { name: "正式项目", exact: true }).click();
    const sidebar = page.getByRole("region", { name: "Room 导航" });
    const openRoom = (name: string) => sidebar.locator(".room-list-row").filter({ hasText: name }).click();
    await openRoom("工作讨论");
    const room = page.getByRole("region", { name: "Project Room 聊天" });
    await expect(room.getByRole("heading", { name: "工作讨论" })).toBeVisible();
    const recipient = room.getByLabel("收件 Agent");
    await expect(recipient).toHaveValue(agent_id);
    const openDetails = room.getByRole("button", { name: "详情", exact: true });
    await openDetails.click();
    const drawer = page.getByRole("dialog", { name: "Room 详情" });
    await expect(drawer.getByRole("button", { name: "关闭 Room 详情" })).toBeFocused();
    const nameInput = drawer.getByRole("textbox", { name: "Room 名称" });
    const save = drawer.getByRole("button", { name: "保存 Room" });
    await nameInput.fill("工作讨论更新");
    await call("subject/project/room-update", { ...scope, expected_revision: 1, name: "并发改名" });
    await save.click();
    await expect(drawer.getByRole("alert")).toContainText("记录已变化");
    await expect(nameInput).toHaveValue("工作讨论更新");
    await save.click();
    await expect(room.getByRole("heading", { name: "工作讨论更新" })).toBeVisible();

    await drawer.getByText("Room 成员", { exact: true }).click();
    await drawer.getByRole("button", { name: "移除 项目协作者", exact: true }).click();
    await expect(drawer.getByText("暂无成员", { exact: true })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(drawer).toBeHidden();
    await expect(openDetails).toBeFocused();
    await expect(recipient.getByRole("option", { name: "项目协作者" })).toHaveCount(0);
    await openDetails.click();
    await drawer.getByText("Room 成员", { exact: true }).click();
    await drawer.getByLabel("项目内 Agent").selectOption(agent_id);
    await drawer.getByRole("button", { name: "加入 Room", exact: true }).click();
    await expect(drawer.getByRole("list", { name: "当前成员" })).toContainText("项目协作者");
    await drawer.getByRole("button", { name: "关闭 Room 详情" }).click();
    await expect(recipient.getByRole("option", { name: "项目协作者" })).toHaveCount(1);
    await recipient.selectOption(agent_id);
    const editor = room.getByLabel("消息", { exact: true });
    const inputPanel = room.locator(".room-message-input");
    expect(await inputPanel.evaluate((form) => Array.from(form.childNodes).some(
      (node) => node.nodeType === Node.TEXT_NODE && node.textContent?.trim() === "0",
    ))).toBe(false);
    await expect(inputPanel.getByRole("button", { name: "发送", exact: true })).toHaveText("↑");
    const messageColumn = room.locator(".project-room-column");
    const handle = room.getByRole("separator", { name: "从右侧调节消息列宽度" });
    await expect(handle).toHaveAttribute("aria-valuenow", "56");
    expect((await messageColumn.boundingBox())?.width).toBeCloseTo(56 * 16, 0);
    expect((await inputPanel.boundingBox())?.width).toBeCloseTo(56 * 16, 0);
    await handle.press("ArrowRight");
    await expect(handle).toHaveAttribute("aria-valuenow", "58");
    expect((await messageColumn.boundingBox())?.width).toBeCloseTo(58 * 16, 0);
    expect((await inputPanel.boundingBox())?.width).toBeCloseTo(58 * 16, 0);
    await handle.dblclick({ position: { x: 5, y: 20 } });
    await expect(handle).toHaveAttribute("aria-valuenow", "56");

    const unfocusedPanel = await inputPanel.boundingBox();
    const unfocusedEditor = await editor.boundingBox();
    await editor.click();
    await expect(editor).toBeFocused();
    expect(await inputPanel.boundingBox()).toEqual(unfocusedPanel);
    expect(await editor.boundingBox()).toEqual(unfocusedEditor);

    await editor.fill("输入法候选");
    await editor.dispatchEvent("keydown", { key: "Enter", isComposing: true });
    await expect(editor).toHaveValue("输入法候选");
    await editor.press("End");
    await editor.press("Shift+Enter");
    await expect(editor).toHaveValue("输入法候选\n");
    const focusedHeight = (await editor.boundingBox())!.height;
    await editor.fill("多行草稿\n".repeat(24));
    expect((await editor.boundingBox())!.height).toBeGreaterThan(focusedHeight);
    expect(await editor.evaluate((element) => element.scrollHeight > element.clientHeight)).toBe(true);
    await expect(room.getByRole("button", { name: "发送", exact: true })).toBeInViewport();

    const text = "请回读这条项目消息";
    await editor.fill(text);
    const delivered = page.waitForResponse((response) => response.url().endsWith("/project-room/messages"));
    await room.getByRole("button", { name: "发送", exact: true }).click();
    const response = await delivered;
    expect(response.ok(), await response.text()).toBe(true);
    const payload = response.request().postDataJSON();
    expect(payload).not.toHaveProperty("branch_id");
    const receipt = await response.json();
    expect(receipt).toMatchObject({
      created: true, client_request_id: payload.client_request_id,
      deliveries: [{ agent_id, state: "pending" }],
    });
    expect(receipt.deliveries[0]).not.toHaveProperty("session_id");

    expect(receipt.deliveries[0].turn_id).toBeNull();
    const consumed = async (address: typeof scope, deliveryId: string) => {
      const lookup = async () => (await call("project-room/transcript", address)).turns.find(
        (row: { delivery_id: string }) => row.delivery_id === deliveryId,
      )?.turn_id;
      await expect.poll(lookup).toEqual(expect.any(String));
      return lookup();
    };
    const firstTurnId = await consumed(scope, receipt.deliveries[0].delivery_id);
    const card = room.locator(`.turn-card[data-turn-id="${firstTurnId}"]`);
    await expect(card).toHaveAttribute("data-status", "open");
    await expect.poll(() => prompts).toMatchObject([
      { model: "test-model", messages: [{ content: "项目交谈" }, { content: text }] },
    ]);
    const management = await page.context().newPage();
    try {
      await management.goto(runtime.url);
      await management.getByRole("button", { name: "正式项目", exact: true }).click();
      await management.getByRole("button", { name: "Agent 管理", exact: true }).click();
      await management.getByRole("button", { name: "项目协作者", exact: true }).click();
      const detail = management.getByRole("region", { name: "Agent 详情" });
      await expect(detail.getByRole("status").filter({ hasText: "处理中" })).toBeVisible();
      const executing = {
        busy: true, turn_id: firstTurnId, instance_id: started.instance_id,
        executing_branch_id: member.default_branch_id,
      };
      const sessions = detail.getByRole("region", { name: "ActionChain" });
      const picker = sessions.getByRole("combobox", { name: "分支", exact: true });
      const roomBranch = firstBranch.branch_id;
      const nativeDirectory = await readBranches();
      expect(nativeDirectory.items).toContainEqual(expect.objectContaining({
        branch_id: roomBranch,
      }));
      expect(nativeDirectory.items.every((branch: object) => !("session_id" in branch))).toBe(true);
      const otherRoomBranch = secondBranch.branch_id;
      const showDialogue = () => sessions.getByText("查看对话历史", { exact: true }).click();
      const sessionHistory = sessions.getByRole("region", { name: "分支对话" });
      await expect(sessions.getByRole("status").filter({ hasText: /^当前/ })).toHaveText("当前有轮次正在执行");
      await detail.getByRole("region", { name: "Agent 概览" }).getByRole("button", { name: "新建分支", exact: true }).click();
      await sessions.getByLabel("新分支名称").fill("独立复盘");
      await sessions.getByRole("button", { name: "创建空白分支" }).click();
      await showDialogue();
      await expect(sessionHistory.getByRole("heading")).toHaveText("正在查看 独立复盘");
      await expect(sessions.getByRole("status").filter({ hasText: /^当前/ })).toHaveText("当前有轮次正在执行");
      await picker.selectOption(roomBranch);
      await showDialogue();
      await expect(sessionHistory.getByText(text, { exact: true })).toBeVisible();
      const lateHistory = Promise.withResolvers<void>();
      const historyHeld = Promise.withResolvers<void>();
      const historyReleased = Promise.withResolvers<void>();
      await management.route("**/project-agent-branch-transcript", async (route) => {
        const held = await route.fetch();
        historyHeld.resolve();
        await lateHistory.promise;
        try {
          await route.fulfill({ response: held });
        } catch {
          // 切换会话时浏览器可以直接撤销旧请求。
        } finally {
          historyReleased.resolve();
        }
      }, { times: 1 });
      try {
        await sessionHistory.getByRole("button", { name: "刷新历史" }).click();
        await historyHeld.promise;
        await picker.selectOption(otherRoomBranch);
        await showDialogue();
        await expect(sessionHistory.getByRole("heading")).toHaveText("正在查看 另室复盘");
        await expect(sessionHistory.getByText("此分支暂无轮次。")).toBeVisible();
      } finally {
        lateHistory.resolve();
      }
      await historyReleased.promise;
      await expect(sessionHistory.getByText(text, { exact: true })).toHaveCount(0);
      await expect(sessions.getByRole("status").filter({ hasText: /^当前/ })).toHaveText("当前有轮次正在执行");
      expect((await call("subject/project/project-agent-get", sessionScope)).runtime).toMatchObject(executing);
      await sessions.getByRole("combobox", { name: "可控轮次" }).selectOption(executing.turn_id);
      const activeTurn = detail.getByRole("list", { name: "活动与挂起轮次" });
      const turnControls = card.getByRole("group", { name: "轮次控制" });
      const pause = turnControls.getByRole("button", { name: "暂停", exact: true });
      const resume = turnControls.getByRole("button", { name: "继续", exact: true });
      await expect(turnControls.getByRole("button")).toHaveCount(1);
      await expect(activeTurn.getByRole("button", { name: "停止", exact: true })).toBeEnabled();
      await expect(pause).toBeEmpty();
      await expect(pause.locator(".turn-icon-pause")).toHaveCSS("border-inline-start-style", "solid");
      await expect(pause.locator(".turn-icon-pause")).toHaveCSS("border-inline-end-style", "solid");
      const lightButton = await pause.evaluate((button) => getComputedStyle(button).backgroundColor);
      await page.emulateMedia({ colorScheme: "dark" });
      await expect(pause).not.toHaveCSS("background-color", lightButton);
      await page.setViewportSize({ width: 390, height: 680 });
      await expect(pause).toBeVisible();
      expect(await turnControls.evaluate((group) => group.scrollWidth <= group.clientWidth)).toBe(true);
      await page.setViewportSize({ width: 1600, height: 760 });
      await page.emulateMedia({ colorScheme: "light" });
      const pauseRequest = page.waitForRequest((value) => value.url().endsWith("/project-agent-turn-pause"));
      await pause.press("Enter");
      expect((await pauseRequest).postDataJSON()).toMatchObject({ mode: "soft", turn_id: executing.turn_id });
      await expect(card.getByRole("status").filter({ hasText: /^正在暂停$/ })).toBeVisible();
      await expect(pause).toBeDisabled();
      await expect(activeTurn.getByText("正在暂停", { exact: false })).toBeVisible();
      releaseReply();
      await expect(turnControls.getByRole("button")).toHaveCount(1);
      await expect(resume).toBeEmpty();
      await expect(resume.locator(".turn-icon-play")).toHaveCSS("border-inline-start-style", "solid");
      await resume.click();
      await expect(detail.getByRole("status").filter({ hasText: "空闲" })).toBeVisible();
      await expect(turnControls).toHaveCount(0);
      await expect(sessions.getByRole("status").filter({ hasText: /^当前/ })).toHaveText("当前没有执行中的轮次。");
      await expect(picker).toHaveValue(otherRoomBranch);
      const chain = sessions;
      await chain.getByText(/^轨迹分支/).click();
      await chain.getByRole("button", { name: "只显示正在浏览的分支" }).click();
      await expect(chain.getByRole("group", { name: "ActionChain 画布" })
        .getByRole("button", { name: "Agent 起点", exact: true })).toBeAttached();
      const secondConfiguration = detail.getByRole("region", { name: "分支配置" });
      const secondPromptInput = secondConfiguration.getByLabel("分支系统提示词");
      const secondEndpointInput = secondConfiguration.getByLabel("分支模型端点");
      const saveSecondConfiguration = secondConfiguration.getByRole("button", { name: "保存分支配置" });
      await expect(secondPromptInput).toHaveValue("项目交谈");
      await secondPromptInput.fill(secondRoomPrompt);
      await saveSecondConfiguration.click();
      await expect(chain.getByRole("button", { name: "分支配置变更", exact: true })).toHaveCount(2);
      await secondEndpointInput.fill("另室未来端点");
      await saveSecondConfiguration.click();
      await expect(chain.getByRole("button", { name: "分支配置变更", exact: true })).toHaveCount(3);
      await expect(secondPromptInput).toHaveValue(secondRoomPrompt);
      await management.route("**/project-agent-chain-history", (route) => route.continue({
        postData: JSON.stringify({ ...route.request().postDataJSON(), limit: 2 }),
      }));
      await picker.selectOption(roomBranch);
      await management.setViewportSize({ width: 430, height: 800 });
      await expect(detail.getByRole("combobox", { name: "分支", exact: true }).locator("option:checked")).toHaveText("main");
      const canvas = chain.getByRole("group", { name: "ActionChain 画布" });
      const viewport = chain.locator(".ac-canvas-viewport");
      const headNode = canvas.getByRole("button", { name: "模型回执", exact: true });
      await expect(canvas.getByRole("button")).toHaveCount(2);
      await expect(canvas.locator(".ac-edge--dashed")).toHaveCount(1);
      await management.emulateMedia({ colorScheme: "light" });
      await expect(headNode.locator(".ac-node-box")).toHaveCSS("fill", "rgb(255, 255, 255)");
      await management.emulateMedia({ colorScheme: "dark" });
      await expect(headNode.locator(".ac-node-box")).toHaveCSS("fill", "rgb(23, 26, 24)");
      expect(await viewport.evaluate((element) => element.scrollWidth - element.clientWidth)).toBeGreaterThan(0);
      await expect.poll(() => viewport.evaluate((element) => element.scrollLeft)).toBeGreaterThan(0);
      await headNode.focus();
      await headNode.press("Enter");
      await expect(headNode).toHaveAttribute("aria-pressed", "true");
      const nodeDetail = chain.getByRole("region", { name: "节点详情" });
      await nodeDetail.getByText("诊断详情", { exact: true }).click();
      await expect(nodeDetail.getByText(firstTurnId, { exact: true })).toBeVisible();
      await expect(nodeDetail.getByText(started.instance_id, { exact: true })).toBeVisible();
      const offset = () => headNode.evaluate((element) => element.getBoundingClientRect().x
        - element.closest(".ac-canvas-viewport")!.getBoundingClientRect().x);
      const originalOffset = await offset();
      await chain.getByRole("button", { name: "加载更早节点" }).click();
      await expect(chain.getByRole("button", { name: "加载更早节点" })).toHaveCount(0);
      await expect(canvas.getByRole("button", { name: "已采用消息", exact: true })).toBeAttached();
      await expect.poll(async () => Math.abs(await offset() - originalOffset)).toBeLessThanOrEqual(1);
      await expect(headNode).toHaveAttribute("aria-pressed", "true");
      await expect(canvas.getByRole("button", { name: "分支历史起点", exact: true })).toBeAttached();
      await expect(canvas.getByRole("button", { name: "Agent 起点", exact: true })).toBeAttached();
      await expect(canvas.locator(".ac-edge--dashed")).toHaveCount(0);
      await viewport.click({ position: { x: 8, y: 8 } });
      await expect(nodeDetail).toHaveCount(0);
      await headNode.focus();
      await headNode.press("Enter");
      await chain.getByLabel("分支名称").fill("轮次结尾分支");
      await chain.getByRole("button", { name: "从轮次结尾派生" }).click();
      await expect(detail.getByRole("combobox", { name: "分支", exact: true }).locator("option:checked")).toHaveText("轮次结尾分支");
      await expect(canvas.getByRole("button", { name: "模型回执", exact: true })).toHaveCount(1);
      await headNode.focus();
      await headNode.press("Enter");
      await expect(nodeDetail.getByRole("heading")).toHaveText("模型回执");
      const configuration = detail.getByRole("region", { name: "分支配置" });
      const branchControls = chain;
      const branchPicker = branchControls.getByRole("combobox", { name: "分支", exact: true });
      await expect(configuration.getByLabel("分支模型端点")).toHaveValue("room-model");
      await configuration.getByLabel("分支模型端点").fill("独立端点配置");
      await configuration.getByLabel("分支系统提示词").fill("只用于该派生分支");
      await configuration.getByRole("button", { name: "保存分支配置" }).click();
      await expect(canvas.getByRole("button", { name: "分支配置变更", exact: true })).toBeAttached();
      await branchPicker.selectOption(roomBranch);
      await expect(configuration.getByLabel("分支模型端点")).toHaveValue("room-model");
      await expect(configuration.getByLabel("分支系统提示词")).toHaveValue("项目交谈");
      await branchPicker.selectOption({ label: "轮次结尾分支" });
      await expect(configuration.getByLabel("分支模型端点")).toHaveValue("独立端点配置");
      await expect(configuration.getByLabel("分支系统提示词")).toHaveValue("只用于该派生分支");
      await branchControls.getByLabel("设置默认分支的 Room").selectOption(room_id);
      await branchControls.getByRole("button", { name: "设为 Room 默认分支" }).click();
      await expect(branchControls.getByText("Room 默认分支 · 轮次结尾分支", { exact: true })).toBeVisible();
      await picker.selectOption(otherRoomBranch);
      await expect(nodeDetail).toHaveCount(0);
      await expect(configuration.getByLabel("分支系统提示词")).toHaveValue(secondRoomPrompt);
      await expect(canvas.getByRole("button", { name: "模型回执", exact: true })).toHaveCount(0);
      await management.setViewportSize({ width: 1280, height: 800 });
      const usage = detail.getByRole("region", { name: "Token 用量" });
      await usage.getByRole("button", { name: "刷新用量" }).click();
      await expect(usage.getByText("已计量 1 次模型回执。")).toBeVisible();
      await expect(usage.locator("dl").first().getByText("26", { exact: true })).toBeVisible();
      await expect(usage.getByLabel("Room 会话")).toHaveValue("");
      await usage.getByLabel("Room 会话").selectOption(room_id);
      await expect(usage.locator("dl").first().getByText("20", { exact: true })).toBeVisible();
    } finally {
      await management.close();
    }
    await expect(card).toHaveAttribute("data-status", "closed");
    await expect(card.locator(".tc-last")).toHaveText("收到项目消息");
    await card.locator(".tc-toggle").click();
    await expect(card.locator(".tc-reply strong")).toHaveText("已完成实际执行");
    const source = room.locator(".project-room-opener").filter({ hasText: text });
    const humanAvatar = (await source.locator(".room-message-avatar").boundingBox())!;
    const agentAvatar = (await card.locator(".tc-avatar").boundingBox())!;
    expect(humanAvatar.x).toBeGreaterThan(agentAvatar.x);
    await expect(source.locator("time")).toHaveAttribute("datetime", /T/);
    await expect(card.locator(".tc-reply ol")).toHaveCSS("list-style-type", "decimal");
    await expect(card.locator(".tc-reply h3")).toHaveCSS("font-weight", "600");
    const raw = await call("project-room/transcript", scope);
    expect(Object.keys(raw).sort()).toEqual(["archive_through", "attachments_enabled", "human_input_enabled",
      "next_before", "project_id", "read_only", "room_id", "title", "turns"]);
    expect(raw).toMatchObject(scope);
    expect(JSON.stringify(raw)).not.toContain(secondRoom.room_id);
    expect(JSON.stringify(raw)).not.toContain(secondRoomPrompt);
    const durable = raw.turns;
    expect(durable.every((turn: { room_id: string }) => turn.room_id === room_id)).toBe(true);
    expect(durable).toMatchObject([{
      turn_id: firstTurnId, message_id: receipt.message_id,
      state: "completed", branch_id: member.default_branch_id, reply: { text: firstReply },
    }]);
    expect(Date.parse(durable[0].submitted_at)).toBeGreaterThan(0);
    expect(Date.parse(durable[0].started_at)).toBeGreaterThanOrEqual(Date.parse(durable[0].submitted_at));
    expect(Date.parse(durable[0].finished_at)).toBeGreaterThanOrEqual(Date.parse(durable[0].started_at));

    await page.reload();
    await expect(card.locator(".tc-reply strong")).toHaveText("已完成实际执行");
    const history = room.getByRole("region", { name: "聊天记录" });
    await history.evaluate((element) => { element.scrollTop = element.scrollHeight; });
    const draft = "保留在工作讨论的草稿\n".repeat(8);
    await editor.fill(draft);
    await expect.poll(() => history.evaluate((element) =>
      Math.round(element.scrollHeight - element.clientHeight - element.scrollTop))).toBe(0);
    await history.evaluate((element) => { element.scrollTop = 108; });
    expect(await history.evaluate((element) => element.scrollTop)).toBe(108);
    await handle.press("ArrowRight");
    await expect(handle).toHaveAttribute("aria-valuenow", "58");
    await expect.poll(() => history.evaluate((element) => element.scrollTop)).toBe(108);
    await openRoom("另室复盘");
    await expect(room.getByRole("heading", { name: "另室复盘" })).toBeVisible();
    await expect(room.getByText("暂无消息。", { exact: true })).toBeVisible();
    await expect(recipient).toHaveValue(agent_id);
    const branchTarget = room.getByRole("combobox", { name: "目标分支" });
    await expect(branchTarget.locator("option:checked")).toHaveText("Room 默认（另室复盘）");
    await expect(branchTarget.getByRole("option", { name: "轮次结尾分支", exact: true })).toHaveCount(1);
    await room.getByLabel("消息", { exact: true }).fill("另一间 Room 的文本");
    await room.getByLabel("消息", { exact: true }).press("Enter");
    await expect(room.locator(".tc-last")).toHaveText("另一间 Room 的回复");
    expect(prompts).toMatchObject([
      { messages: [{ content: "项目交谈" }, { content: text }] },
      { model: "second-model", messages: [{ content: secondRoomPrompt }, { content: "另一间 Room 的文本" }] },
    ]);
    expect(secondMember.default_branch_id).not.toBe(member.default_branch_id);
    await page.getByRole("tab", { name: "工作讨论更新", exact: true }).click();
    await expect(card.locator(".tc-reply strong")).toHaveText("已完成实际执行");
    await expect(editor).toHaveValue(draft);
    await expect(room.getByLabel("收件 Agent")).toHaveValue(agent_id);
    await expect(handle).toHaveAttribute("aria-valuenow", "58");
    await expect.poll(() => history.evaluate((element) => element.scrollTop)).toBe(108);

    const previous = new URL(page.url());
    expect(previous.searchParams.get("room")).toBe(room_id);
    expect(previous.searchParams.get("project")).toBe(project_id);

    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    await page.goto(new URL(previous.pathname + previous.search, runtime.url).href);
    await expect(card).toHaveAttribute("data-status", "closed");
    await expect(card.locator(".tc-last")).toHaveText("收到项目消息");
    await card.locator(".tc-toggle").click();
    await expect(card.locator(".tc-reply strong")).toHaveText("已完成实际执行");
    expect((await call("project-room/transcript", scope)).turns).toEqual(durable);
    expect((await readBranch(firstBranch)).turns).toMatchObject([{
      turn_id: firstTurnId, text, reply: { text: firstReply },
    }]);
    expect((await readBranch(secondBranch)).turns).toMatchObject([{
      branch_id: secondBranch.branch_id, text: "另一间 Room 的文本", reply: { text: "另一间 Room 的回复" },
    }]);
    const branchDirectory = await readBranches();
    expect(branchDirectory.items).toContainEqual(expect.objectContaining({
      name: "独立复盘",
    }));
    expect(branchDirectory.items.every((row: object) => !("session_id" in row))).toBe(true);
    const roomBranches = (await call(chainPath("branches"), firstChain)).items;
    const branch = roomBranches.find((row: { branch_id: string }) => row.branch_id === member.default_branch_id);
    const forked = roomBranches.find((row: { name: string }) => row.name === "轮次结尾分支");
    expect(forked.name).toBe("轮次结尾分支");
    const inherited = await call(chainPath("history"), { ...firstChain, branch_id: forked.branch_id });
    expect(inherited.items.slice(0, 2)).toMatchObject([
      { node_id: forked.head_node_id, branch_id: forked.branch_id, kind: "configuration_changed" },
      { node_id: inherited.items[0].parent_node_id, branch_id: branch.branch_id, kind: "model_replied", settlement: "turn_completed" },
    ]);
    expect(await call("subject/project/project-agent-branch-configuration", {
      ...firstChain, branch_id: forked.branch_id,
    })).toMatchObject({
      source_node_id: forked.head_node_id,
      configuration: { model_endpoint: "独立端点配置", system_prompt: "只用于该派生分支" },
    });
    expect((await post(chainPath("fork"), {
      ...firstChain, branch_id: branch.branch_id, node_id: forked.head_node_id, name: "越过分支头", request_id: "out-of-branch",
    })).status()).toBe(404);
    const nodeScope = { ...firstChain, branch_id: branch.branch_id, node_id: branch.head_node_id };
    const chainHead = await call(chainPath("node"), nodeScope);
    expect(chainHead).toMatchObject({
      branch_id: branch.branch_id, kind: "model_replied", settlement: "turn_completed", turn_id: firstTurnId,
    });
    const slice = { ...firstChain, branch_id: branch.branch_id, limit: 1 };
    const latestChain = await call(chainPath("history"), slice);
    expect(latestChain.items).toMatchObject([{ node_id: chainHead.node_id, kind: chainHead.kind }]);
    const previousNodes = await call(chainPath("history"), { ...slice, before: latestChain.next_cursor });
    expect(previousNodes.items[0].node_id).toBe(chainHead.parent_node_id);
    expect((await call(chainPath("history"), { ...slice, ...secondChain })).items).toEqual(latestChain.items);
    expect((await call(chainPath("node"), { ...nodeScope, ...secondChain })).node_id).toBe(chainHead.node_id);
    expect((await post(chainPath("history"), { ...slice, limit: 21 })).status()).toBe(400);
    const usage = await call("subject/project/project-agent-usage", { project_id, agent_id, window: "all" });
    expect(usage.totals).toMatchObject({ calls: 2, measured_calls: 1, input_tokens: 20, output_tokens: 6 });
    expect(usage.rooms).toEqual(expect.arrayContaining([
      { room_id, name: "工作讨论更新" }, { room_id: secondRoom.room_id, name: "另室复盘" },
    ]));

    await expect(branchTarget.locator("option:checked")).toHaveText("Room 默认（轮次结尾分支）");
    await branchTarget.selectOption(branch.branch_id);
    const explicitText = "明确投递到 main";
    await editor.fill(explicitText);
    await page.reload();
    await expect(branchTarget).toHaveValue(branch.branch_id);
    await expect(editor).toHaveValue(explicitText);
    await expect(room.getByRole("button", { name: "发送", exact: true })).toBeEnabled();
    const roomSend = "**/api/project-room/messages";
    await page.route(roomSend, (route) => route.abort(), { times: 1 });
    const firstAttempt = page.waitForRequest((request) => request.url().endsWith("/project-room/messages"));
    await editor.press("Enter");
    const explicitPayload = (await firstAttempt).postDataJSON();
    expect(explicitPayload).toMatchObject({ ...scope, agent_id, branch_id: branch.branch_id, text: explicitText });
    await expect(room.getByRole("alert").filter({ hasText: "投递结果待确认" })).toBeVisible();
    // 等待发送期间，即使新稿最终与原文相同，也不能用旧回执清空。
    const intercepted = Promise.withResolvers<void>();
    const release = Promise.withResolvers<void>();
    await page.route(roomSend, async (route) => {
      intercepted.resolve();
      await release.promise;
      await route.continue();
    }, { times: 1 });
    const retried = page.waitForResponse((response) => response.url().endsWith("/project-room/messages"));
    await editor.press("Enter");
    await intercepted.promise;
    try {
      await editor.fill("下一条草稿");
      await editor.fill(explicitText);
    } finally {
      release.resolve();
    }
    const explicitResponse = await retried;
    expect(explicitResponse.request().postDataJSON()).toEqual(explicitPayload);
    expect(explicitResponse.ok(), await explicitResponse.text()).toBe(true);
    const explicitReceipt = await explicitResponse.json();
    expect(explicitReceipt).toMatchObject({
      created: true, deliveries: [{ branch_id: branch.branch_id }],
    });
    await expect(inputPanel).toHaveAttribute("aria-busy", "false");
    await expect(editor).toHaveValue(explicitText);
    await editor.fill("");
    const explicitTurn = {
      delivery_id: explicitReceipt.deliveries[0].delivery_id, branch_id: branch.branch_id, text: explicitText, state: "completed",
    };
    await expect.poll(async () => (await readBranch(firstBranch)).turns.find(
      (turn: { delivery_id: string }) => turn.delivery_id === explicitTurn.delivery_id,
    )).toMatchObject(explicitTurn);
    expect((await call("subject/project/room-member-list", scope)).items).toMatchObject([
      { agent_id, default_branch_id: forked.branch_id },
    ]);

    const latest = await call("subject/project/room-get", scope);
    const removed = await call("subject/project/room-member-remove", { ...scope, agent_id, expected_revision: latest.revision });
    const replay = await call("project-room/messages", payload);
    expect(replay).toMatchObject({
      created: false, message_id: receipt.message_id,
      deliveries: [{ turn_id: firstTurnId, branch_id: branch.branch_id, state: "completed" }],
    });
    const refused = await post("project-room/messages", { ...payload, client_request_id: "after-removal" });
    expect(refused.status()).toBe(409);
    expect(await refused.json()).toMatchObject({ error: "ROOM_READ_ONLY" });
    await call("subject/project/room-archive", { ...scope, expected_revision: removed.revision });
    await expect(room.getByLabel("消息", { exact: true })).toBeDisabled();
    await expect(card).toBeVisible();
    expect((await post("project-room/transcript/archive", scope)).status()).toBe(409);
    await call("subject/project/project-agent-stop", sessionScope);
    expect((await readBranches()).items).toContainEqual(expect.objectContaining({ branch_id: firstBranch.branch_id }));
    expect((await readBranch(firstBranch)).turns).toMatchObject([{
      turn_id: firstTurnId, reply: { text: firstReply },
    }, explicitTurn]);
    expect(prompts).toHaveLength(3);
    expect(submittedTexts).toEqual([text, "另一间 Room 的文本", explicitText, explicitText]);
    expect((await post(chainPath("fork"), {
      ...firstChain, branch_id: branch.branch_id, node_id: branch.head_node_id, name: "归档后", request_id: "archived-room",
    })).status()).toBe(409);

    await page.setViewportSize({ width: 390, height: 680 });
    await page.emulateMedia({ colorScheme: "dark" });
    await page.evaluate(() => { document.documentElement.style.fontSize = "110%"; });
    await expect(handle).toBeHidden();
    await expect(inputPanel).toHaveCSS("background-color", "rgb(23, 26, 24)");
    const opener = source.locator(".project-room-opener-text");
    await expect(opener).toHaveCSS("background-color", "rgb(91, 110, 225)");
    await expect(opener).toHaveCSS("color", "rgb(255, 255, 255)");
    await expect(editor).toBeInViewport();
    expect(await room.evaluate((element) => element.scrollWidth)).toBeLessThanOrEqual(390);

    // 用真实 Worker 验证摘要用于下一次对话，且旧轮次仍可回读。
    const restarted = await call("subject/project/project-agent-start", sessionScope);
    const sendSecond = (text: string) => call("project-room/messages", {
      project_id, room_id: secondRoom.room_id, agent_id, client_request_id: crypto.randomUUID(), text,
    });
    for (const text of ["近期一", "近期二", "近期三", "近期四"]) await sendSecond(text);
    await expect.poll(async () => (await readBranch(secondBranch)).turns.filter(
      (turn: { state: string }) => turn.state === "completed",
    )).toHaveLength(5);
    const beforeCompaction = (await readBranches()).items.find((row: { branch_id: string }) => row.branch_id === secondBranch.branch_id);
    const branchScope = { ...secondChain, branch_id: beforeCompaction.branch_id };
    const statusPath = "subject/project/project-agent-branch-compaction-status";
    const compactPath = "subject/project/project-agent-branch-compact";
    const earlier = await call(chainPath("fork"), {
      ...branchScope, node_id: beforeCompaction.head_node_id, name: "压缩前分支", request_id: "before-compaction",
    });
    const controls = await page.context().newPage();
    try {
      await controls.goto(runtime.url);
      await controls.getByRole("button", { name: "正式项目", exact: true }).click();
      await controls.getByRole("button", { name: "Agent 管理", exact: true }).click();
      await controls.getByRole("button", { name: "项目协作者", exact: true }).click();
      await controls.getByRole("combobox", { name: "分支", exact: true }).selectOption(beforeCompaction.branch_id);
      const chain = controls.getByRole("region", { name: "ActionChain" });
      const compact = chain.getByRole("region", { name: "分支上下文压缩" });
      const receiptResponse = controls.waitForResponse((value) => value.url().endsWith("/project-agent-branch-compact"));
      await compact.getByRole("button", { name: "压缩所选分支" }).click();
      const accepted = await receiptResponse;
      expect(accepted.ok(), await accepted.text()).toBe(true);
      const { request_id } = await accepted.json();
      expect(accepted.request().postDataJSON()).toMatchObject({
        ...sessionScope, branch_id: beforeCompaction.branch_id,
        expected_head: beforeCompaction.head_node_id,
      });
      expect(accepted.request().postDataJSON()).not.toHaveProperty("session_id");
      await expect(compact.getByRole("status")).toHaveText("分支上下文已压缩。");
      const status = await call(statusPath, { ...branchScope, request_id });
      expect(status.request).toMatchObject({ request_id, state: "done", outcome: "compacted" });
      expect(status.summary).toMatchObject({ node_id: expect.any(String), through_sequence: expect.any(String) });
      await expect(compact.getByText(/摘要已覆盖至投递序号/)).toBeVisible();
      await expect(compact.getByText(/估算占用.*模型窗口占用未知/)).toBeVisible();
      await expect(compact.getByText(/压缩用量.*0\/1 次调用有计量/)).toBeVisible();
      expect(status.usage).toMatchObject({ dialogue: { calls: 5 }, compaction: { calls: 1 } });
      expect(await call(statusPath, { ...branchScope, branch_id: earlier.branch_id })).toMatchObject({ summary: null });
      const later = await call(chainPath("fork"), {
        ...branchScope, node_id: status.summary.node_id, name: "压缩后分支", request_id: "after-compaction",
      });
      expect(await call(statusPath, { ...branchScope, branch_id: later.branch_id })).toMatchObject({ summary: status.summary });
      await chain.getByRole("button", { name: "刷新 ActionChain" }).click();
      const branchPicker = controls.getByRole("combobox", { name: "分支", exact: true });
      await branchPicker.selectOption(earlier.branch_id);
      await expect(compact).toHaveAttribute("aria-busy", "false");
      await expect(compact.getByText(/摘要已覆盖至投递序号/)).toHaveCount(0);
      await branchPicker.selectOption(later.branch_id);
      await expect(compact.getByText(/摘要已覆盖至投递序号/)).toBeVisible();
      await expect(compact.getByText(/压缩用量/)).toHaveCount(0);
      expect((await post(statusPath, { ...branchScope, branch_id: earlier.branch_id, request_id })).status()).toBe(404);
      expect((await post(compactPath, {
        ...branchScope, expected_head: beforeCompaction.head_node_id, request_id: "stale-compaction",
      })).status()).toBe(409);
      expect((await post("subject/project/project-agent-context-compact", {
        ...secondChain, request_id: "retired-endpoint", instance_id: started.instance_id,
      })).status()).toBe(404);
      expect(restarted.instance_id).not.toBe(started.instance_id);
      await sendSecond("压缩后一轮");
      await expect.poll(() => prompts.at(-1)).toMatchObject({ messages: [
        { content: secondRoomPrompt }, { role: "user", content: "此前对话摘要：\n另一间 Room 摘要" },
        { content: "近期一" }, { content: "另一间 Room 的回复" },
        { content: "近期二" }, { content: "另一间 Room 的回复" },
        { content: "近期三" }, { content: "另一间 Room 的回复" },
        { content: "近期四" }, { content: "另一间 Room 的回复" }, { content: "压缩后一轮" },
      ] });
      expect((await readBranch(secondBranch)).turns).toEqual(expect.arrayContaining([
        expect.objectContaining({ text: "另一间 Room 的文本" }),
      ]));
      for (let index = 1; index <= 6; index++) await sendSecond(`归档验收 ${index}`);
      const secondScope = { project_id, room_id: secondRoom.room_id };
      await expect.poll(async () => (await call("project-room/transcript", secondScope)).turns.filter(
        (turn: { state: string }) => turn.state === "completed",
      )).toHaveLength(12);
      const heldTurn = await sendSecond(stopText);
      const heldId = await consumed(secondScope, heldTurn.deliveries[0].delivery_id);
      const stopping = controls.getByRole("list", { name: "活动与挂起轮次" });
      await expect.poll(() => prompts.at(-1)).toMatchObject({
        messages: expect.arrayContaining([{ role: "user", content: stopText }]),
      });
      await controls.getByRole("combobox", { name: "可控轮次" }).selectOption(heldId);
      const stopResponse = controls.waitForResponse((value) => value.url().endsWith("/project-agent-turn-pause"));
      await stopping.getByRole("button", { name: "停止", exact: true }).click();
      const stopped = await stopResponse;
      expect(stopped.ok(), await stopped.text()).toBe(true);
      expect(stopped.request().postDataJSON()).toMatchObject({
        mode: "hard", turn_id: heldId,
      });
      await expect(stopping.getByText(/已暂停/)).toBeVisible();

      const secondUrl = new URL(previous.pathname + previous.search, runtime.url);
      secondUrl.searchParams.set("room", secondRoom.room_id);
      await page.goto(secondUrl.href);
      const roomDetails = room.getByRole("button", { name: "详情", exact: true });
      await expect(roomDetails).toBeVisible();
      await expect(page.getByRole("button", { name: "归档较早消息" })).toHaveCount(0);
      await roomDetails.click();
      const drawer = page.getByRole("dialog", { name: "Room 详情" });
      const archiveButton = drawer.getByRole("button", { name: "归档较早消息" });
      await archiveButton.click();
      await expect(drawer.getByText("已归档较早的历史。")).toBeVisible();
      await drawer.getByRole("button", { name: "关闭 Room 详情" }).click();
      await expect(roomDetails).toBeFocused();
      const archivedMessage = room.getByText("近期一", { exact: true });
      await expect(archivedMessage).toHaveCount(0);
      await expect(room.getByText("归档验收 6", { exact: true })).toBeAttached();
      const more = room.getByRole("button", { name: "加载更多归档消息" });
      await more.click();
      await expect(archivedMessage).toBeVisible();
      await page.reload();
      await expect(more).toBeVisible();
      await expect(archivedMessage).toHaveCount(0);
      await page.route("**/api/project-room/transcript", (route) =>
        route.fulfill({ status: 403, json: { error: "ACCESS_DENIED" } }));
      await page.evaluate(() => window.dispatchEvent(new Event("focus")));
      await expect(room.getByText("无权读取此 Room。")).toBeVisible();
      await expect(room.locator("[data-room-delivery]")).toHaveCount(0);
      await expect(room.locator(".project-room-composer")).toHaveCount(0);
      await expect(more).toHaveCount(0);
    } finally {
      await controls.close();
    }
  } finally {
    releaseReply();
    heldForStop.resolve();
    await runtime?.stop();
    await new Promise<void>((resolve) => model.close(() => resolve()));
    await rm(directory, { recursive: true, force: true });
  }
});
