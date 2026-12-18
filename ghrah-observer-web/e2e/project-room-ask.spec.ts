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
const ask = { package: "ghrah.human_input", version: "0.1.0", member: "ask" };
const questions = [
  { id: "text", kind: "text", prompt: "希望补充什么？" },
  { id: "format", kind: "choice", prompt: "选择格式", options: [
    { value: "plain", label: "纯文本" }, { value: "table", label: "表格" },
  ] },
  { id: "scope", kind: "choice", prompt: "选择范围", multiple: true, options: [
    { value: "a", label: "甲" }, { value: "b", label: "乙" },
  ] },
];

test("Ask 持久等待释放单槽，正式 Room 可在运行时重启后答复原轮次", async ({ browser, page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-room-ask-"));
  const socket = join(directory, "control.sock");
  const database = join(directory, "agentconf.db");
  const calls: string[] = [];
  const toolResults: { tool_call_id: string; content: string }[] = [];
  const model = createServer(async (incoming, response) => {
    try {
      let raw = "";
      for await (const chunk of incoming) raw += chunk;
      const body = JSON.parse(raw);
      const last = body.messages.at(-1);
      let message;
      if (last.role === "tool") {
        toolResults.push(last);
        message = { content: "收到答复，原轮次已继续。" };
      } else {
        calls.push(last.content);
        message = ["请先提问", "请并发答复"].includes(last.content) ? {
          content: null,
          tool_calls: [{ id: "original-ask", type: "function",
            function: { name: "ask", arguments: JSON.stringify({ questions }) } }],
        } : { content: "独立分支已执行。" };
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
    config.create_model_endpoint("browser", "ask", "test-ask", "openai.chat_completions")
`, database, `http://127.0.0.1:${address.port}/v1`]);
    const workspace = join(directory, "workspace");
    await mkdir(workspace);
    const manifest = await writeAgentconfManifest(directory, database);
    runtime = await start(manifest, socket);

    const post = (path: string, data: object) => request.post(`${runtime!.url}/api/${path}`, { data });
    async function call(path: string, data: object) {
      const response = await post(path, data);
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }
    const project = (action: string, data: object) => call(`subject/project/${action}`, data);
    const { project_id } = await project("project-create", { request_id: "project", name: "问答项目" });
    await project("workspace-attach", {
      project_id, request_id: "workspace", name: "工作区", path: workspace, expected_revision: 0,
    });
    const { template_id } = await call("subject/agent-templates/create", {
      request_id: "template",
      config: { metadata: { namespace: "e2e", name: "ask" }, model: { endpoint_name: "ask" }, available_members: [conversation].map(templateMember) },
    });
    const { agent_id } = await project("project-agent-create", {
      project_id, request_id: "agent", name: "问答助手", template_id, template_revision: 1,
      abilities: [conversation],
    });
    const agent = { project_id, agent_id };
    const addRoom = async (name: string, request_id: string) => {
      const { room_id } = await project("room-create", { project_id, request_id, name });
      const { branch_id } = await project("project-agent-branch-create", {
        ...agent, name, request_id: `branch-${request_id}`,
      });
      const { default_branch_id } = await project("room-member-add", {
        ...agent, room_id, expected_revision: 0, branch_id,
      });
      return { room_id, default_branch_id };
    };
    const first = await addRoom("问答 Room", "first");
    const other = await addRoom("独立 Room", "other");
    await project("project-agent-ability-grant", { ...agent, ref: ask });
    await project("project-agent-ability-bind", { ...agent, ref: ask, name: "ask" });
    const branchScope = { ...agent, room_id: first.room_id, branch_id: first.default_branch_id };
    const baseline = await project("project-agent-branch-configuration", branchScope);
    await project("project-agent-branch-configure", {
      ...branchScope, request_id: "ask", expected_head: baseline.head_node_id,
      configuration: { ...baseline.configuration, tool_mode: "override", abilities: [ask], bindings: [{ name: "ask", ref: ask }] },
    });
    await project("project-agent-start", agent);
    const send = (room_id: string, client_request_id: string, text: string) =>
      call("project-room/messages", { ...agent, room_id, client_request_id, text });
    const transcript = (room_id: string) => call("project-room/transcript", { project_id, room_id });
    const { deliveries: [{ delivery_id }] } = await send(first.room_id, "question", "请先提问");
    const original = async () => (await transcript(first.room_id)).turns.find(
      (turn: { delivery_id: string }) => turn.delivery_id === delivery_id,
    );
    await expect.poll(original).toMatchObject({ state: "paused", error: "WAITING_HUMAN_INPUT" });
    const waiting = await original();
    const { turn_id } = waiting;
    const manual = await post("subject/project/project-agent-turn-resume", {
      ...branchScope, turn_id, delivery_id: waiting.delivery_id, generation: waiting.generation,
      instance_id: waiting.instance_id, request_id: "manual",
    });
    expect(manual.status()).toBe(409);
    expect(await manual.json()).toMatchObject({ error: "WAITING_HUMAN_INPUT" });
    await send(first.room_id, "queued", "原分支队列");
    await send(other.room_id, "independent", "另一分支");
    await expect.poll(() => transcript(other.room_id)).toMatchObject({
      turns: [{ state: "completed", reply: { text: "独立分支已执行。" } }],
    });
    expect(calls).toEqual(["请先提问", "另一分支"]);
    const requestId = waiting.human_input.request_id;
    const wrongRoom = await post("project-room/respond", {
      ...agent, room_id: other.room_id, request_id: requestId, answers: null,
    });
    expect(wrongRoom.status()).toBe(404);
    const roomScope = { project_id, room_id: first.room_id };
    const activeRoom = await project("room-get", roomScope);
    const archived = await project("room-archive", { ...roomScope, expected_revision: activeRoom.revision });
    const archivedReply = await post("project-room/respond", {
      ...agent, room_id: first.room_id, request_id: requestId, answers: null,
    });
    expect(archivedReply.status()).toBe(409);
    await project("room-restore", { ...roomScope, expected_revision: archived.revision });

    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    expect((await original()).human_input).toEqual(waiting.human_input);
    if ((await project("project-agent-get", agent)).runtime.phase === "disabled") {
      await project("project-agent-start", agent);
    }
    await page.goto(runtime.url);
    await page.getByRole("button", { name: "问答项目", exact: true }).click();
    await page.getByRole("region", { name: "Room 导航" }).locator(".room-list-row")
      .filter({ hasText: "问答 Room" }).click();
    const card = page.locator(`[data-turn-id="${turn_id}"]`);
    await expect(card).toHaveAttribute("data-status", "waiting_human_input");
    const form = card.getByRole("form", { name: "答复 Agent 提问" });
    const submit = form.getByRole("button", { name: "提交答复" });
    await expect(submit).toBeDisabled();
    await form.getByRole("textbox", { name: "希望补充什么？" }).fill("补充背景");
    await form.getByRole("radio", { name: "表格" }).check();
    await form.getByRole("checkbox", { name: "乙" }).check();
    await form.getByRole("checkbox", { name: "甲" }).check();
    await submit.click();
    await expect(form).toHaveCount(0);
    await expect(card).toHaveAttribute("data-status", "closed");
    await expect(card).toContainText("收到答复，原轮次已继续。");
    expect(await original()).toMatchObject({ generation: waiting.generation + 1 });
    expect(toolResults).toHaveLength(1);
    expect(toolResults[0]?.tool_call_id).toBe("original-ask");
    const answers = [
      { id: "text", text: "补充背景" }, { id: "format", selected: ["table"] },
      { id: "scope", selected: ["a", "b"] },
    ];
    expect(JSON.parse(toolResults[0]!.content)).toEqual({ request_id: requestId, status: "responded", answers });
    const replay = { ...agent, room_id: first.room_id, request_id: requestId };
    expect(await call("project-room/respond", { ...replay, answers }))
      .toEqual({ request_id: requestId, status: "responded" });
    expect((await post("project-room/respond", { ...replay, answers: null })).status()).toBe(409);

    const { deliveries: [{ delivery_id: racedDelivery }] } = await send(first.room_id, "race", "请并发答复");
    const race = async () => (await transcript(first.room_id)).turns.find(
      (turn: { delivery_id: string }) => turn.delivery_id === racedDelivery,
    );
    await expect.poll(race).toMatchObject({ state: "paused", error: "WAITING_HUMAN_INPUT" });
    const racedRequest = (await race()).human_input.request_id;
    const secondBrowser = await browser.newContext();
    try {
      const target = { ...replay, request_id: racedRequest };
      const [reply, competing] = await Promise.all([
        post("project-room/respond", { ...target, answers }),
        secondBrowser.request.post(`${runtime.url}/api/project-room/respond`, {
          data: { ...target, answers: null },
        }),
      ]);
      expect([reply.status(), competing.status()].sort()).toEqual([200, 409]);
      const winner = reply.ok() ? "responded" : "cancelled";
      await expect.poll(race).toMatchObject({ state: "completed" });
      expect(toolResults).toHaveLength(2);
      expect(JSON.parse(toolResults[1]!.content)).toMatchObject({ request_id: racedRequest, status: winner });
    } finally {
      await secondBrowser.close();
    }
  } finally {
    await runtime?.stop();
    await new Promise<void>((resolve) => model.close(() => resolve()));
    await rm(directory, { recursive: true, force: true });
  }
});
