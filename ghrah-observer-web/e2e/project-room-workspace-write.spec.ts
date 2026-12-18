import { templateMember } from "./template-member.ts";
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
const shell = { package: "ghrah.shell", version: "0.1.0", member: "execute_command" };

for (const tool of [write, shell]) test(`正式 Room 重启后可卡内批准和拒绝 ${tool.member}`, async ({ page, request }) => {
  const isShell = tool === shell;
  if (isShell && !process.env.GHRAH_REQUIRE_BUBBLEWRAP) {
    const available = process.platform === "linux" && await execute("bwrap", ["--version"]).then(
      () => true, () => false,
    );
    test.skip(!available, "需要 Linux Bubblewrap");
  }
  const directory = await mkdtemp(join(tmpdir(), "ghrah-room-workspace-"));
  const socket = join(directory, "control.sock");
  const database = join(directory, "agentconf.db");
  const workspace = join(directory, "workspace");
  const results: { tool_call_id: string; content: string }[] = [];
  const content = "批准后的正文\n";
  const command = (name: string) => `printf '%s\\n' '批准后的正文' >> ${name}.txt`;
  const kind = isShell ? "workspace_shell" : "workspace_write";
  const decision = isShell ? "执行" : "写入";
  const model = createServer(async (incoming, response) => {
    try {
      let raw = "";
      for await (const chunk of incoming) raw += chunk;
      const last = JSON.parse(raw).messages.at(-1);
      const name = last.content === "请求批准" ? "approved" : "denied";
      const message = last.role === "tool" ? { content: "原工具调用已结算。" } : {
        content: null,
        tool_calls: [{
          id: name, type: "function", function: {
            name: tool.member,
            arguments: JSON.stringify(isShell ? { command: command(name) } : { file_path: `${name}.txt`, content }),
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
      config: { metadata: { namespace: "e2e", name: "writer" }, model: { endpoint_name: "write" }, available_members: [conversation].map(templateMember) },
    });
    const { agent_id } = await project("project-agent-create", {
      project_id, request_id: "agent", name: "文件助手", template_id, template_revision: 1,
      abilities: [conversation],
    });
    const agent = { project_id, agent_id };
    const { room_id } = await project("room-create", { project_id, request_id: "room", name: "文件 Room" });
    const { default_branch_id } = await project("room-member-add", { ...agent, room_id, expected_revision: 0 });
    const paths = await project("workspace-agent-get", agent);
    await project("workspace-agent-configure", {
      ...agent, expected_revision: paths.revision, override: paths.override,
      read_roots: [workspace], write_roots: [workspace],
    });
    await project("project-agent-start", agent);
    await project("project-agent-ability-grant", { ...agent, ref: tool });
    await project("project-agent-ability-bind", { ...agent, ref: tool, name: tool.member });
    const scope = { ...agent, room_id, branch_id: default_branch_id };
    const baseline = await project("project-agent-branch-configuration", scope);
    await project("project-agent-branch-configure", {
      ...scope, request_id: "write", expected_head: baseline.head_node_id,
      configuration: {
        ...baseline.configuration, tool_mode: "override", abilities: [tool], bindings: [{ name: tool.member, ref: tool }],
      },
    });
    const send = (text: string, client_request_id: string) =>
      call("project-room/messages", { ...agent, room_id, client_request_id, text });
    const { deliveries: [{ delivery_id }] } = await send("请求批准", "approve");
    const transcript = () => call("project-room/transcript", { project_id, room_id });
    await expect.poll(transcript).toMatchObject({
      turns: [{ delivery_id, turn_id: expect.any(String), state: "paused", human_input: isShell
        ? { kind, command: command("approved"), cwd: workspace, write_roots: [workspace] }
        : { kind, preview: content } }],
    });
    const { turn_id, human_input: original } = (await transcript()).turns[0];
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
    const approval = (id: string) => card(id).getByRole("region", {
      name: isShell ? "审批 Workspace Shell 执行" : "审批 Workspace 文件写入",
    });
    await expect(card(turn_id)).toHaveAttribute("data-status", "waiting_human_input");
    await expect(approval(turn_id)).toContainText(isShell ? command("approved") : written);
    await expect(approval(turn_id)).toContainText(content.trim());
    await approval(turn_id).getByRole("button", { name: `批准${decision}` }).click();
    await expect(card(turn_id)).toHaveAttribute("data-status", "closed");
    await expect(approval(turn_id)).toHaveCount(0);
    expect(results).toHaveLength(1);
    expect(results[0]?.tool_call_id).toBe("approved");
    const returned = JSON.parse(results[0]!.content);
    if (!process.env.GHRAH_REQUIRE_BUBBLEWRAP && isShell && returned.error === "SANDBOX_START_FAILED") {
      test.skip(true, "宿主禁止 Bubblewrap 创建命名空间");
    }
    expect(await readFile(written, "utf8")).toBe(content);
    if (isShell) {
      expect(returned).toMatchObject({
        exit_code: 0, command: command("approved"),
        receipt: { started: true, backend: "bubblewrap", actual: { write_roots: [workspace] } },
      });
    } else {
      expect(returned).toEqual({ file_path: written, bytes_written: Buffer.byteLength(content) });
    }

    const { deliveries: [{ delivery_id: deniedDelivery }] } = await send("请求拒绝", "deny");
    const deniedRow = async () => (await transcript()).turns.find(
      (row: { delivery_id: string }) => row.delivery_id === deniedDelivery,
    );
    await expect.poll(deniedRow).toMatchObject({ state: "paused" });
    const denied = (await deniedRow()).turn_id;
    await approval(denied).getByRole("button", { name: `拒绝${decision}` }).click();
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
