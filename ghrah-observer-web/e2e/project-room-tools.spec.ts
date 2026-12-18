import { templateMember } from "./template-member.ts";
import { expect, test } from "@playwright/test";
import { execFile } from "node:child_process";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import { root, start, writeAgentconfManifest } from "./observer-runtime.ts";

const execute = promisify(execFile);
const conversation = {
  package: "ghrah.core", version: "0.1.0", member: "conversation", kind: "operation",
};
const sessionInfo = { package: "ghrah.core", version: "0.1.0", member: "branch_info" };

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
            { id: "allowed", type: "function", function: { name: "branch_info", arguments: "{}" } },
            { id: "invalid", type: "function", function: { name: "branch_info", arguments: '{"session_id":"invalid"}' } },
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
      config: { metadata: { namespace: "e2e", name: "tools" }, model: { endpoint_name: "tools" }, available_members: [conversation].map(templateMember) },
    });
    const { agent_id } = await project("project-agent-create", {
      project_id, request_id: "agent", name: "工具协作者", template_id,
      template_revision: 1, abilities: [conversation],
    });
    const agent = { project_id, agent_id };
    const { room_id } = await project("room-create", { project_id, request_id: "room", name: "调用记录" });
    const { default_branch_id } = await project("room-member-add", { ...agent, room_id, expected_revision: 0 });
    await project("project-agent-ability-grant", { ...agent, ref: sessionInfo });
    await project("project-agent-ability-bind", { ...agent, ref: sessionInfo, name: "branch_info" });
    const scope = { ...agent, room_id, branch_id: default_branch_id };
    const { items: [branch] } = await project("project-agent-chain-branches", scope);
    const branchScope = { ...scope, branch_id: branch.branch_id };
    const baseline = await project("project-agent-branch-configuration", branchScope);
    await project("project-agent-branch-configure", {
      ...branchScope,
      request_id: "tools",
      expected_head: baseline.head_node_id,
      configuration: {
        ...baseline.configuration, tool_mode: "override", abilities: [sessionInfo],
        bindings: [{ name: "branch_info", ref: sessionInfo }],
      },
    });
    const { deliveries: [{ delivery_id }] } = await call("project-room/messages", {
      ...agent, room_id, client_request_id: "inspect", text: "请核对会话",
    });

    await page.goto(runtime.url);
    await page.getByRole("button", { name: "工具项目", exact: true }).click();
    await page.getByRole("region", { name: "Room 导航" }).locator(".room-list-row")
      .filter({ hasText: "调用记录" }).click();
    const extra = await call("project-room/messages", {
      ...agent, room_id, client_request_id: "more", text: "再核实一次", purpose: "supplement",
    });
    const row = page.locator('[data-room-delivery="' + delivery_id + '"]');
    const supplement = page.locator('[data-room-delivery="' + extra.deliveries[0].delivery_id + '"]');
    await expect(row).toContainText("等待执行");
    await expect(supplement).toContainText("等待执行");
    await expect(row.getByRole("button")).toHaveCount(0);
    await project("project-agent-start", agent);
    await expect(supplement).toContainText("已补充到本轮");
    await expect(supplement.locator(".turn-card")).toHaveCount(0);
    const card = page.locator(`[data-room-delivery="${delivery_id}"] .turn-card`);
    await card.getByRole("button", { name: "展开 工具协作者 的轮次步骤" }).click();
    await expect(card).toHaveAttribute("data-status", "open");
    const tools = card.locator("[data-turn-node]");
    await expect(tools.locator(".node-title")).toHaveText(["branch_info", "branch_info"]);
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

test("从 Room 收件分支一次选择三个 FS 工具并保留自定义别名", async ({ page, request }) => {
  test.setTimeout(60_000);
  const directory = await mkdtemp(join(tmpdir(), "ghrah-branch-fs-tools-"));
  const socket = join(directory, "control.sock");
  const database = join(directory, "agentconf.db");
  const workspace = join(directory, "workspace");
  const content = "分支文件标记\n";
  const names = ["list_directory", "read_file", "search_files"];
  const fs = (member: string) => ({ package: "ghrah.fs", version: "0.1.0", member });
  const declarations = new Map<string, { function: { name: string; parameters: object } }[]>();
  const results = new Map<string, Record<string, unknown>>();
  const settingsWrites: string[] = [];
  const model = createServer(async (incoming, response) => {
    try {
      let raw = "";
      for await (const chunk of incoming) raw += chunk;
      const body = JSON.parse(raw);
      const messages = body.messages;
      const last = messages.at(-1);
      const prompt = messages.findLast((item: { role: string }) => item.role === "user").content;
      let message;
      if (last.role === "tool") {
        const returned = messages.slice(-3);
        expect(body.tools).toEqual(declarations.get(prompt));
        expect(returned.map((item: { tool_call_id: string }) => item.tool_call_id))
          .toEqual(["list", "read", "search"]);
        results.set(prompt, Object.fromEntries(returned.map(
          (item: { tool_call_id: string; content: string }) => [item.tool_call_id, JSON.parse(item.content)],
        )));
        message = { content: "三个文件工具均已结算" };
      } else {
        declarations.set(prompt, body.tools ?? []);
        const readName = prompt === "通过别名读取" ? "read_note" : "read_file";
        const batch = [
          ["list", "list_directory", { dir_path: "." }],
          ["read", readName, { file_path: "note.txt" }],
          ["search", "search_files", { path: ".", pattern: "分支文件标记" }],
        ] as const;
        message = ["首轮使用模板默认工具", "用默认名读取", "通过别名读取"].includes(prompt)
          ? { content: null, tool_calls: batch.map(([id, name, args]) => ({
            id, type: "function", function: { name, arguments: JSON.stringify(args) },
          })) }
          : { content: "纯文本已结算" };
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
    config.create_model_endpoint("browser", "fs", "test-fs", "openai.chat_completions")
`, database, `http://127.0.0.1:${address.port}/v1`]);
    await mkdir(workspace);
    const note = join(workspace, "note.txt");
    await writeFile(note, content);
    const manifest = await writeAgentconfManifest(directory, database);
    runtime = await start(manifest, socket);

    async function call(path: string, data: object) {
      const answer = await request.post(`${runtime!.url}/api/${path}`, { data });
      expect(answer.ok(), `${path} ${await answer.text()}`).toBe(true);
      return answer.json();
    }

    const project = (action: string, data: object) => call(`subject/project/${action}`, data);
    const { project_id } = await project("project-create", { request_id: "project", name: "分支工具项目" });
    await project("workspace-attach", {
      project_id, request_id: "workspace", name: "FS 工作区", path: workspace, expected_revision: 0,
    });
    const { template_id } = await call("subject/agent-templates/create", {
      request_id: "template",
      config: {
        metadata: { namespace: "e2e", name: "branch_fs" }, model: { endpoint_name: "fs" },
        available_members: [conversation, ...names.map(fs)].map(templateMember),
      },
    });
    const { agent_id } = await project("project-agent-create", {
      project_id, request_id: "agent", name: "分支工具助手", template_id,
      template_revision: 1,
    });
    const agent = { project_id, agent_id };
    const initialBindings = await call("core/ability/ability-bindings", { agent_id });
    expect(initialBindings.bindings.map((item: { name: string }) => item.name)).toEqual(names);
    const bindings = await call("core/ability/ability-bindings-replace", {
      agent_id, expected_version: initialBindings.version,
      bindings: names.map((name) => ({ ref: fs(name), name })),
    });
    expect(bindings.bindings.map((item: { name: string }) => item.name)).toEqual(names);
    async function room(name: string, key: string) {
      const { room_id } = await project("room-create", { project_id, request_id: key, name });
      const { branch_id } = await project("project-agent-branch-create", {
        ...agent, name, request_id: `branch-${key}`,
      });
      const { default_branch_id } = await project("room-member-add", {
        ...agent, room_id, expected_revision: 0, branch_id,
      });
      return { room_id, default_branch_id };
    }
    const configured = await room("配置房间", "target");
    const untouched = await room("独立房间", "other");
    const workspaceConfig = await project("workspace-agent-get", agent);
    await project("workspace-agent-configure", {
      ...agent, expected_revision: workspaceConfig.revision, override: null,
      read_roots: [workspace], write_roots: [],
    });
    const plainSession = { ...agent, room_id: untouched.room_id, branch_id: untouched.default_branch_id };
    const { items: [plainBranch] } = await project("project-agent-chain-branches", plainSession);
    const plainScope = { ...plainSession, branch_id: plainBranch.branch_id };
    const plain = await project("project-agent-branch-configuration", plainScope);
    await project("project-agent-branch-configure", {
      ...plainScope, request_id: "text-only", expected_head: plain.head_node_id,
      configuration: { ...plain.configuration, tool_mode: "text_only" },
    });
    await project("project-agent-start", agent);

    async function turn(roomId: string, requestId: string, text: string) {
      const { deliveries: [{ delivery_id }] } = await call("project-room/messages", {
        ...agent, room_id: roomId, client_request_id: requestId, text,
      });
      async function current() {
        const { turns } = await call("project-room/transcript", { project_id, room_id: roomId });
        return turns.find((row: { delivery_id: string }) => row.delivery_id === delivery_id);
      }
      await expect.poll(current).toMatchObject({ state: "completed" });
      return current();
    }

    const first = await turn(configured.room_id, "first", "首轮使用模板默认工具");
    expect(first.tool_calls.map((item: { name: string }) => item.name)).toEqual(names);
    expect(declarations.get("首轮使用模板默认工具")?.map((item) => item.function.name)).toEqual(names);
    expect(declarations.get("首轮使用模板默认工具")?.[1]?.function.parameters)
      .toMatchObject({ required: ["file_path"], properties: { file_path: { type: "string" } } });
    const session = { ...agent, room_id: configured.room_id, branch_id: configured.default_branch_id };
    const initial = await project("project-agent-chain-branches", session);
    const [main] = initial.items;
    const branch = await project("project-agent-chain-fork", {
      ...session, branch_id: main.branch_id, node_id: main.head_node_id, name: "FS 收件分支", request_id: "fork",
    });
    await call("project-room/default-branch", {
      ...agent, room_id: configured.room_id, branch_id: branch.branch_id,
      expected_revision: initial.room_delivery.revision,
    });
    const scope = { ...session, branch_id: branch.branch_id };
    const configuration = () => project("project-agent-branch-configuration", scope);
    let snapshot = await configuration();
    expect(snapshot.configuration.tool_mode).toBe("inherit");
    expect(snapshot.tools.filter((item: { declared: boolean }) => item.declared)).toHaveLength(3);
    expect(snapshot.tool_candidates.map((item: { aliases: string[] }) => item.aliases)).toEqual(names.map((name) => [name]));

    page.on("request", (outgoing) => {
      if (outgoing.method() !== "POST") return;
      const action = new URL(outgoing.url()).pathname.split("/").at(-1) ?? "";
      if (["project-agent-branch-configure", "project-agent-ability-bind"].includes(action)) {
        settingsWrites.push(action);
      }
    });
    await page.goto(runtime.url);
    await page.getByRole("button", { name: "分支工具项目", exact: true }).click();
    await page.getByRole("button", { name: "Agent 管理", exact: true }).click();
    await page.getByRole("button", { name: "分支工具助手", exact: true }).click();
    await page.getByRole("combobox", { name: "分支", exact: true }).selectOption(branch.branch_id);
    await expect(page.getByText("Room 默认分支 · FS 收件分支")).toBeVisible();
    const form = page.getByRole("region", { name: "分支配置" });
    const save = form.getByRole("button", { name: "保存分支配置" });
    await form.getByLabel("分支工具策略").selectOption("override");
    for (const name of names) await form.getByRole("checkbox", { name: new RegExp(`^${name}\\b`) }).check();
    await save.click();
    await expect(form.getByText("已启用，执行端口已登记", { exact: true })).toHaveCount(3);
    snapshot = await configuration();
    expect(snapshot.configuration.bindings).toEqual(names.map((name) => ({
      name, ref: fs(name), binding_id: expect.any(String),
    })));
    expect(settingsWrites).toEqual(["project-agent-branch-configure"]);
    expect(snapshot.tools.map((item: { declared: boolean }) => item.declared)).toEqual([true, true, true]);

    async function verifyFiles(prompt: string, key: string, readName: string) {
      const completed = await turn(configured.room_id, key, prompt);
      expect(completed.branch_id).toBe(branch.branch_id);
      expect(completed.tool_calls).toEqual(["list_directory", readName, "search_files"].map(
        (name, i) => ({ call_id: ["list", "read", "search"][i], name, state: "completed", error: null }),
      ));
      expect(declarations.get(prompt)?.map((item) => item.function.name)).toEqual(
        ["list_directory", readName, "search_files"],
      );
      expect(results.get(prompt)).toMatchObject({
        list: { entries: [{ name: "note.txt" }] },
        read: { content },
        search: { matches: [{ file: note, line: 1, text: content.trim() }] },
      });
    }
    await verifyFiles("用默认名读取", "default", "read_file");
    expect((await configuration()).last_claim).toMatchObject({
      exclusive: true, supports_tool_calls: true, declarations: names.map((name) => ({ name })),
    });
    await form.getByRole("button", { name: "刷新分支配置" }).click();
    await expect(form.getByText("已启用，执行端口已登记", { exact: true })).toHaveCount(3);

    const alias = form.getByRole("textbox", { name: "工具名 read_file", exact: true });
    await alias.fill("list_directory");
    await save.click();
    await expect(form.getByRole("alert")).toContainText("ghrah.fs@0.1.0/list_directory");
    await expect(form.getByRole("alert")).toContainText("ghrah.fs@0.1.0/read_file");
    expect((await configuration()).configuration.bindings).toEqual(snapshot.configuration.bindings);

    await alias.fill("read_note");
    await save.click();
    await expect(form.getByRole("checkbox", { name: /^read_file · read_note/ })).toBeChecked();
    await expect(form.getByRole("checkbox", { name: /^read_file ghrah\.fs/ })).not.toBeChecked();
    expect(settingsWrites).toEqual(Array(3).fill("project-agent-branch-configure"));
    const saved = await configuration();
    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    expect((await configuration()).configuration.bindings).toEqual(saved.configuration.bindings);
    if ((await project("project-agent-get", agent)).runtime.phase === "disabled") {
      await project("project-agent-start", agent);
    }
    await verifyFiles("通过别名读取", "custom", "read_note");
    await turn(untouched.room_id, "other-text", "独立房间仍然用纯文本");
    expect(declarations.get("独立房间仍然用纯文本")).toEqual([]);
    expect((await project("project-agent-branch-configuration", {
      ...session, branch_id: main.branch_id,
    })).configuration.bindings).toEqual([]);
  } finally {
    await runtime?.stop();
    await new Promise<void>((resolve) => model.close(() => resolve()));
    await rm(directory, { recursive: true, force: true });
  }
});


test("分支配置完整展示 120 个领取别名并可保存和刷新", async ({ page, request }) => {
  test.skip(process.platform !== "linux", "共享结果需要 Linux memfd");
  test.setTimeout(60_000);
  const directory = await mkdtemp(join(tmpdir(), "ghrah-large-configuration-"));
  const database = join(directory, "agentconf.db");
  const model = createServer((incoming, response) => {
    incoming.resume();
    response.writeHead(200, { "Content-Type": "application/json" })
      .end(JSON.stringify({ choices: [{ message: { content: "完成" } }] }));
  });
  let runtime: Awaited<ReturnType<typeof start>> | undefined;
  const previous = process.env.GHRAH_SHARED_MAPPING;
  try {
    await new Promise<void>((resolve, reject) => {
      model.once("error", reject);
      model.listen(0, "127.0.0.1", resolve);
    });
    const address = model.address();
    if (!address || typeof address === "string") throw new Error("模型端点缺少端口");
    await execute(join(root, ".venv/bin/python"), ["-c", `
import sys
from pathlib import Path
from agentconf import AgentsConfig
with AgentsConfig(Path(sys.argv[1])) as config:
    config.create_provider("browser", "openai", sys.argv[2])
    config.create_model_endpoint("browser", "tools", "test-tools", "openai.chat_completions")
`, database, `http://127.0.0.1:${address.port}/v1`]);
    const manifest = await writeAgentconfManifest(directory, database);
    process.env.GHRAH_SHARED_MAPPING = "1";
    runtime = await start(manifest, join(directory, "control.sock"));
    async function call(path: string, data: object) {
      const response = await request.post(`${runtime!.url}/api/${path}`, { data });
      expect(response.ok(), path).toBe(true);
      return response.json();
    }
    const project = (action: string, data: object) => call(`subject/project/${action}`, data);
    const { project_id } = await project("project-create", { request_id: "project", name: "配置回读" });
    const { template_id } = await call("subject/agent-templates/create", {
      request_id: "template",
      config: { metadata: { namespace: "e2e", name: "large" }, model: { endpoint_name: "tools" }, available_members: [conversation].map(templateMember) },
    });
    const { agent_id } = await project("project-agent-create", {
      project_id, request_id: "agent", name: "多工具助手", template_id, template_revision: 1,
    });
    const agent = { project_id, agent_id };
    const { room_id } = await project("room-create", { project_id, request_id: "room", name: "领取" });
    const { default_branch_id } = await project("room-member-add", { ...agent, room_id, expected_revision: 0 });
    const grant = { ...agent, ref: sessionInfo };
    await project("project-agent-ability-grant", grant);
    await project("project-agent-ability-unbind", { ...agent, name: sessionInfo.member });
    const names = Array.from({ length: 120 }, (_, i) => "alias" + String(i + 1).padStart(3, "0"));
    for (const name of names) await project("project-agent-ability-bind", { ...grant, name });
    await project("project-agent-start", agent);
    await call("project-room/messages", { ...agent, room_id, client_request_id: "claim", text: "执行" });
    await expect.poll(async () => (await call("project-room/transcript", { project_id, room_id }))
      .turns[0]?.state).toBe("completed");
    const scope = { ...agent, room_id, branch_id: default_branch_id };
    const read = () => project("project-agent-branch-configuration", scope);
    const initial = await read();
    expect(initial.last_claim.declarations).toHaveLength(names.length);
    async function open() {
      await page.goto(runtime!.url);
      await page.getByRole("button", { name: "配置回读", exact: true }).click();
      await page.getByRole("button", { name: "Agent 管理", exact: true }).click();
      await page.getByRole("button", { name: "多工具助手", exact: true }).click();
      await page.getByRole("combobox", { name: "分支", exact: true }).selectOption(default_branch_id);
      await expect(form).toContainText(names.join("、"));
    }
    const form = page.getByRole("region", { name: "分支配置" });
    const prompt = form.getByLabel("分支系统提示词");
    await open();
    await prompt.fill("保存后核对");
    await form.getByRole("button", { name: "保存分支配置" }).click();
    await expect.poll(async () => (await read()).configuration.system_prompt).toBe("保存后核对");
    await open();
    await expect(prompt).toHaveValue("保存后核对");
    expect((await read()).last_claim).toEqual(initial.last_claim);
  } finally {
    if (previous === undefined) delete process.env.GHRAH_SHARED_MAPPING;
    else process.env.GHRAH_SHARED_MAPPING = previous;
    await runtime?.stop();
    await new Promise<void>((resolve) => model.close(() => resolve()));
    await rm(directory, { recursive: true, force: true });
  }
});
