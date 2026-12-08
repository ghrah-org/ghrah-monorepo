import { expect, test } from "@playwright/test";
import { execFile } from "node:child_process";
import { mkdir, mkdtemp, readFile, rm, stat } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import { root, start, writeAgentconfManifest } from "./observer-runtime.ts";

const execute = promisify(execFile);
const conversation = {
  package: "ghrah.core", version: "0.1.0", member: "conversation", kind: "operation",
};
const write = { package: "ghrah.fs", version: "0.1.0", member: "write_file" };

test("正式 Room 卡内可在重启后批准 Workspace 写入，也可拒绝写入", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-room-write-"));
  const socket = join(directory, "control.sock");
  const database = join(directory, "agentconf.db");
  const workspace = join(directory, "workspace");
  const results: { tool_call_id: string; content: string }[] = [];
  const content = "批准后的正文\n";
  const model = createServer(async (incoming, response) => {
    try {
      let raw = "";
      for await (const chunk of incoming) raw += chunk;
      const last = JSON.parse(raw).messages.at(-1);
      const name = last.content === "请求批准" ? "approved" : "denied";
      const message = last.role === "tool" ? { content: "原写入调用已结算。" } : {
        content: null,
        tool_calls: [{
          id: name, type: "function", function: {
            name: "write_file", arguments: JSON.stringify({ file_path: `${name}.txt`, content }),
          },
        }],
      };
      if (last.role === "tool") results.push(last);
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
    config.create_model_endpoint("browser", "write", "test-write", "openai.chat_completions")
`, database, `http://127.0.0.1:${address.port}/v1`]);
    await mkdir(workspace);
    const manifest = await writeAgentconfManifest(directory, database);
    runtime = await start(manifest, socket);
    async function call(path: string, data: object) {
      const response = await request.post(`${runtime!.url}/api/${path}`, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }
    const project = (path: string, data: object) => call(`subject/project/${path}`, data);
    const { project_id } = await project("project-create", { request_id: "project", name: "文件项目" });
    await project("workspace-attach", {
      project_id, request_id: "mount", name: "工作区", path: workspace, expected_revision: 0,
    });
    const { template_id } = await call("subject/agent-templates/create", {
      request_id: "template",
      config: { namespace: "e2e", name: "writer", endpoint_name: "write", abilities: [conversation] },
    });
    const { agent_id } = await project("project-agent-create", {
      project_id, request_id: "agent", name: "文件助手", template_id, template_revision: 1,
      abilities: [conversation],
    });
    const agent = { project_id, agent_id };
    const { room_id } = await project("room-create", { project_id, request_id: "room", name: "文件 Room" });
    const { session_id } = await project("room-member-add", { ...agent, room_id, expected_revision: 0 });
    const paths = await project("workspace-agent-get", agent);
    await project("workspace-agent-configure", {
      ...agent, expected_revision: paths.revision, override: paths.override,
      read_roots: [workspace], write_roots: [workspace],
    });
    await project("project-agent-start", agent);
    await project("project-agent-ability-grant", { ...agent, ref: write });
    await project("project-agent-ability-bind", { ...agent, ref: write, name: "write_file" });
    const { items: [branch] } = await project("project-agent-chain-branches", { ...agent, session_id });
    const scope = { ...agent, session_id, branch_id: branch.branch_id };
    const baseline = await project("project-agent-branch-configuration", scope);
    await project("project-agent-branch-configure", {
      ...scope, request_id: "write", expected_head: baseline.head_node_id,
      configuration: {
        ...baseline.configuration, abilities: [write], bindings: [{ name: "write_file", ref: write }],
      },
    });
    const send = (text: string, client_request_id: string) =>
      call("project-room/messages", { ...agent, room_id, client_request_id, text });
    const { deliveries: [{ turn_id }] } = await send("请求批准", "approve");
    const transcript = () => call("project-room/transcript", { project_id, room_id });
    await expect.poll(transcript).toMatchObject({
      turns: [{ turn_id, state: "paused", human_input: { kind: "workspace_write", preview: content } }],
    });
    const original = (await transcript()).turns[0].human_input;
    const written = join(workspace, "approved.txt");
    await expect(stat(written)).rejects.toMatchObject({ code: "ENOENT" });
    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    expect((await transcript()).turns[0].human_input).toEqual(original);
    if ((await project("project-agent-get", agent)).runtime.phase === "disabled") {
      await project("project-agent-start", agent);
    }
    await page.goto(runtime.url);
    await page.getByRole("button", { name: "文件项目", exact: true }).click();
    await page.getByRole("region", { name: "Room 导航" }).locator(".room-list-row")
      .filter({ hasText: "文件 Room" }).click();

    const card = (id: string) => page.locator(`[data-turn-id="${id}"]`);
    const approval = (id: string) => card(id).getByRole("region", { name: "审批 Workspace 文件写入" });
    await expect(card(turn_id)).toHaveAttribute("data-status", "waiting_human_input");
    await expect(approval(turn_id)).toContainText(written);
    await expect(approval(turn_id)).toContainText(content.trim());
    await approval(turn_id).getByRole("button", { name: "批准写入" }).click();
    await expect(card(turn_id)).toHaveAttribute("data-status", "closed");
    await expect(approval(turn_id)).toHaveCount(0);
    expect(await readFile(written, "utf8")).toBe(content);
    expect(results).toHaveLength(1);
    expect(results[0]?.tool_call_id).toBe("approved");
    expect(JSON.parse(results[0]!.content)).toEqual({ file_path: written, bytes_written: Buffer.byteLength(content) });

    const { deliveries: [{ turn_id: denied }] } = await send("请求拒绝", "deny");
    await approval(denied).getByRole("button", { name: "拒绝写入" }).click();
    await expect(card(denied)).toHaveAttribute("data-status", "closed");
    await expect(stat(join(workspace, "denied.txt"))).rejects.toMatchObject({ code: "ENOENT" });
    expect(results).toHaveLength(2);
    expect(results[1]?.tool_call_id).toBe("denied");
    expect(JSON.parse(results[1]!.content)).toEqual({ error: "APPROVAL_DENIED" });
  } finally {
    await runtime?.stop();
    await new Promise<void>((resolve) => model.close(() => resolve()));
    await rm(directory, { recursive: true, force: true });
  }
});
