// SPDX-License-Identifier: Apache-2.0
// 两个受信发行目录共用一个新建实例。每次切换均经正式 CLI 停机、更新并重新连接。
import { chromium, expect } from "@playwright/test";
import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync } from "node:fs";
import { mkdir, readFile, realpath, stat, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { join, resolve } from "node:path";
import { promisify } from "node:util";
import { templateMember } from "./template-member.ts";

const [cli, python, rust, root] = process.argv.slice(2).map((p) => resolve(p));
if (!root) throw new Error("需要提供 ghrah、Python 和 Rust 的同版发行目录、全新验收目录");
const execute = promisify(execFile);
await mkdir(root);
const workspace = join(root, "workspace");
const home = join(root, "home");
const install = join(root, "instances");
const instance = join(install, "desktop");
const current = join(instance, "current");
await mkdir(home);
await mkdir(workspace);
const env = { ...process.env, HOME: home, GHRAH_HOME: install, UV_OFFLINE: "1" };
for (const key of ["VIRTUAL_ENV", "PYTHONPATH", "GHRAH_MONOREPO_ROOT"]) delete env[key];
const read = (file) => readFile(file, "utf8");
const readJson = async (file) => JSON.parse(await read(file));
const profile = (await readJson(join(python, "runtime-plan.json"))).id;
expect(["agent-room", "subject-project", "subject-abilities", "ghrah"]).toContain(profile);
expect((await readJson(join(rust, "runtime-plan.json"))).id).toBe(profile);
const launches = [];
const effects = [];
const requests = [];
const content = "批准后的正文\n";
let url, dataInode;
const model = createServer(async (incoming, response) => {
  try {
    let body = "";
    for await (const chunk of incoming) body += chunk;
    const { messages } = JSON.parse(body);
    const last = messages.at(-1);
    let message;
    if (profile === "agent-room") {
      requests.push(messages.filter((m) => m.role !== "system").map((m) => m.content));
      message = { content: "已收到" + last.content };
    } else if (last.role === "tool") {
      effects.push({ id: last.tool_call_id, result: JSON.parse(last.content) });
      message = { content: "原工具调用已结算。" };
    } else {
      const id = last.content;
      if (!["approved", "denied", "cancelled"].includes(id)) throw new Error("非预期请求");
      requests.push(id);
      const args = JSON.stringify({ file_path: id + ".txt", content });
      message = { content: null, tool_calls: [{ id, type: "function", function: { name: "write_file", arguments: args } }] };
    }
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify({ choices: [{ message }] }));
  } catch {
    response.writeHead(400).end();
  }
});

async function command(action, ...args) {
  const json = action !== "stop";
  const { stdout } = await execute(cli, ["distro", action, "desktop", ...args, ...(json ? ["--json"] : [])],
    { cwd: root, env, timeout: 120_000 });
  return json ? JSON.parse(stdout).data : null;
}

async function stop() {
  const state = await command("status");
  const entry = launches.at(-1);
  const pid = state.init.kernel_pid;
  const children = (await read(`/proc/${pid}/task/${pid}/children`)).trim().split(/\s+/).map(Number);
  const manager = Number((await read(`/proc/${pid}/stat`)).split(" ")[3]);
  expect(children.length).toBeGreaterThanOrEqual(Object.keys(state.init.services).length);
  await command("stop");
  expect((await command("status")).state).toBe("stopped");
  const tree = [state.pid, manager, pid, ...children];
  await expect.poll(() => tree.filter((n) => existsSync("/proc/" + n))).toEqual([]);
  const events = (await read(state.log)).split("\n").filter((line) => line.startsWith('{"event"')).map(JSON.parse);
  expect(events.map((e) => e.event)).toEqual(["ready", "stopped"]);
  expect(events[1].kernel_exit_code).toBe(0);
  if (entry.backend === "rust") expect(events[1]).toMatchObject({ clean: true, children_reaped: true, domains_live: 0 });
  Object.assign(entry, { tree, reaped: true });
}

async function boot(release, backend) {
  if (launches.length) await stop();
  const selected = await command(launches.length ? "update" : "install", "--release", release);
  const generation = await realpath(current);
  expect(generation).toBe(join(instance, "generations", selected.generation));
  const inode = (await stat(join(instance, "data"))).ino;
  dataInode ??= inode;
  expect(inode).toBe(dataInode);
  const plan = await readJson(join(current, "runtime-plan.json"));
  expect(plan.schema).toBe(backend === "rust" ? 4 : 3);
  expect(plan.id).toBe(profile);
  if (launches.length) {
    expect(selected.recovery).toMatchObject({ profile, to: selected.generation });
    expect(selected.recovery.data_identity[2]).toBe(inode);
  }
  await command("start");
  let state;
  await expect.poll(async () => {
    state = await command("status");
    if (state.state === "failed") throw new Error(state.error);
    return state.state === "running" && state.init.live;
  }, { timeout: 60_000 }).toBe(true);
  const proc = "/proc/" + state.init.kernel_pid;
  const exe = await realpath(proc + "/exe");
  if (backend === "rust") {
    expect(exe).toBe(join(generation, plan.system.kernel));
    expect(createHash("sha256").update(await readFile(proc + "/exe")).digest("hex")).toBe(state.init.kernel.sha256);
  } else {
    expect(exe).toBe(await realpath(join(current, "env/.venv/bin/python")));
    expect((await read(proc + "/cmdline")).split("\0").slice(1, 4)).toEqual(["-m", "ghrah_kernel", "_kernel"]);
  }
  expect(await realpath(join(instance, "last-good"))).toBe(generation);
  url = state.addresses.observer;
  expect(Object.keys(state.init.services)).toEqual(expect.arrayContaining(plan.boot));
  launches.push({ generation, exe, backend, kernel: state.init.kernel_pid, dataInode });
  console.log(backend, selected.generation, state.init.kernel_pid);
}

const browser = await chromium.launch();
const page = await browser.newPage();
const call = async (path, data) => {
  const response = await page.request.post(url + "/api/" + path, { data });
  expect(response.ok(), await response.text()).toBe(true);
  return response.json();
};
const project = (path, data) => call("subject/project/" + path, data);
async function configureModel(name) {
  await call("agentconf/provider-create", {
    config: { name: "browser", provider_type: "openai", base_url: "http://127.0.0.1:" + model.address().port + "/v1" },
  });
  await call("agentconf/endpoint-create", {
    config: { name, provider_name: "browser", model_name: "test-write", api_format: "openai.chat_completions" },
  });
}

async function reconnectObserver() {
  const before = await command("status");
  const old = before.init.services.observer.pid;
  const entry = launches.at(-1);
  const catalog = async () => {
    const response = await page.request.get(url + "/observer/directory");
    expect(response.ok()).toBe(true);
    return (await response.json()).nodes.map((node) => node.id).sort();
  };
  const nodes = await catalog();
  expect(nodes.length).toBeGreaterThan(0);
  const parent = Number((await read("/proc/" + old + "/stat")).split(") ")[1].split(" ")[1]);
  expect(parent).toBe(entry.kernel);
  process.kill(old, "SIGKILL");
  let current;
  await expect.poll(async () => {
    current = await command("status");
    const next = current.init?.services?.observer;
    return next?.phase === "ready" && next.pid !== old;
  }, { timeout: 30_000 }).toBe(true);
  expect(current.init.kernel_pid).toBe(entry.kernel);
  for (const [key, service] of Object.entries(before.init.services)) {
    if (key !== "observer" && service.pid) expect(current.init.services[key].pid).toBe(service.pid);
  }
  url = current.addresses.observer;
  await expect.poll(catalog, { timeout: 20_000 }).toEqual(nodes);
  expect(existsSync("/proc/" + old)).toBe(false);
  entry.observer = { old, new: current.init.services.observer.pid, nodes, otherServicesStable: true };
  await page.goto(url);
}

async function chatRoundTrip() {
  await configureModel("deepseek-v4.1-flash");
  const turns = [];
  const snapshot = async () => {
    const response = await page.request.get(url + "/api/room/chat");
    expect(response.ok()).toBe(true);
    return (await response.json()).turns;
  };
  async function readBack() {
    await page.goto(url);
    const history = page.getByRole("log", { name: "对话记录" });
    for (const { text } of turns) {
      await expect(history.getByText("已收到" + text, { exact: true })).toHaveCount(1, { timeout: 20_000 });
    }
    const messages = await snapshot();
    expect(messages).toHaveLength(turns.length);
    for (const [i, turn] of turns.entries()) {
      expect(messages[i]).toMatchObject({ message_id: turn.message_id, reply_to: turn.message_id });
    }
  }
  async function send(text) {
    const data = { text, client_request_id: "request-" + turns.length };
    const result = await call("room/chat", data);
    expect(result).toMatchObject({ created: true, state: "queued" });
    turns.push({ ...data, message_id: result.message_id });
    await readBack();
  }
  await send("首轮");
  await boot(rust, "rust");
  await readBack();
  await send("次轮");
  await reconnectObserver();
  await readBack();
  await boot(python, "python");
  await readBack();
  const { text, client_request_id, message_id } = turns[1];
  expect(await call("room/chat", { text, client_request_id })).toMatchObject({ created: false, message_id });
  expect((await page.request.post(url + "/api/room/chat", {
    data: { text: "不同请求", client_request_id },
  })).status()).toBe(409);
  await readBack();
  expect(requests).toEqual([["首轮"], ["首轮", "已收到首轮", "次轮"]]);
  return { turns, requests, duplicate: message_id, conflict: 409 };
}

async function projectRoundTrip() {
  const { project_id } = await project("project-create", { name: "试用项目", request_id: "trial" });
  const marker = join(workspace, "test.txt");
  await writeFile(marker, "workspace");
  const mount = { project_id, name: "目录", expected_revision: 0 };
  const denied = await page.request.post(url + "/api/subject/project/workspace-attach", {
    data: { ...mount, request_id: "forbidden", path: join(instance, "data/init") },
  });
  expect(denied.status()).toBe(403);
  await project("workspace-attach", { ...mount, request_id: "mount", path: workspace });
  const rooms = [];
  async function readBack() {
    await page.goto(url);
    await expect(page.getByRole("button", { name: "试用项目", exact: true })).toBeVisible();
    expect((await project("project-list", {})).items.map((p) => p.project_id)).toEqual([project_id]);
    expect((await project("room-list", { project_id })).items.map((r) => r.room_id)).toEqual(rooms);
    expect(JSON.stringify(await project("workspace-list", { project_id }))).toContain(workspace);
    expect(await read(marker)).toBe("workspace");
  }
  await readBack();
  await boot(rust, "rust");
  await readBack();
  const params = { project_id, name: "新房间", request_id: "room" };
  rooms.push((await project("room-create", params)).room_id);
  await reconnectObserver();
  await readBack();
  await boot(python, "python");
  await readBack();
  expect((await project("room-create", params)).room_id).toBe(rooms[0]);
  await readBack();
  return { project_id, rooms, workspace: true, protected: 403 };
}

async function approvalRoundTrip() {
  await configureModel("write");
  const conversation = { package: "ghrah.core", version: "0.1.0", member: "conversation", kind: "operation" };
  const tool = { package: "ghrah.fs", version: "0.1.0", member: "write_file" };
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
  const transcript = () => call("project-room/transcript", { project_id, room_id });
  const pending = async (id) => {
    const { deliveries: [{ delivery_id }] } = await call("project-room/messages", {
      ...agent, room_id, client_request_id: id, text: id,
    });
    const row = async () => (await transcript()).turns.find((turn) => turn.delivery_id === delivery_id);
    await expect.poll(row, { timeout: 20_000 }).toMatchObject({ state: "paused", human_input: { preview: content } });
    expect(existsSync(join(workspace, id + ".txt"))).toBe(false);
    return row();
  };
  const card = (turn) => page.locator(`[data-turn-id="${turn.turn_id}"]`);
  async function reopen(turn) {
    expect((await project("project-agent-get", agent)).runtime.phase).toBe("ready");
    const restored = (await transcript()).turns.find((r) => r.turn_id === turn.turn_id);
    expect(restored.human_input).toEqual(turn.human_input);
    await page.goto(url);
    await page.getByRole("button", { name: "文件项目", exact: true }).click();
    await page.getByRole("region", { name: "Room 导航" }).locator(".room-list-row").filter({ hasText: "文件 Room" }).click();
    await expect(card(turn)).toHaveAttribute("data-status", "waiting_human_input");
  }
  const approval = await pending("approved");
  await boot(rust, "rust");
  await reopen(approval);
  await reconnectObserver();
  await reopen(approval);
  await card(approval).getByRole("button", { name: "批准写入" }).click();
  await expect(card(approval)).toHaveAttribute("data-status", "closed");
  const written = join(workspace, "approved.txt");
  expect(await read(written)).toBe(content);
  const original = await stat(written);
  const cancel = await pending("cancelled");
  await expect(card(cancel)).toHaveAttribute("data-status", "waiting_human_input");
  const { turn_id, delivery_id, branch_id, instance_id, generation } = cancel;
  await project("project-agent-turn-abort", {
    ...agent, room_id, turn_id, delivery_id, branch_id, instance_id, generation, request_id: "abort-write",
  });
  const cancelled = async () => (await transcript()).turns.find((r) => r.turn_id === cancel.turn_id);
  await expect.poll(cancelled).toMatchObject({ state: "interrupted", error: "TURN_ABORTED" });
  await expect(card(cancel)).toHaveAttribute("data-status", "aborted");
  const denial = await pending("denied");
  await boot(python, "python");
  expect(launches[0].generation).toBe(launches[2].generation);
  await reopen(denial);
  await card(denial).getByRole("button", { name: "拒绝写入" }).click();
  await expect(card(denial)).toHaveAttribute("data-status", "closed");
  const turns = (await transcript()).turns.map(({ turn_id, state }) => ({ turn_id, state }));
  expect(turns).toEqual([
    { turn_id: approval.turn_id, state: "completed" },
    { turn_id: cancel.turn_id, state: "interrupted" },
    { turn_id: denial.turn_id, state: "completed" },
  ]);
  expect(requests).toEqual(["approved", "cancelled", "denied"]);
  expect(effects).toEqual([
    { id: "approved", result: { file_path: written, bytes_written: Buffer.byteLength(content) } },
    { id: "denied", result: { error: "APPROVAL_DENIED" } },
  ]);
  expect(await read(written)).toBe(content);
  expect((await stat(written)).mtimeMs).toBe(original.mtimeMs);
  for (const name of ["denied", "cancelled"]) expect(existsSync(join(workspace, name + ".txt"))).toBe(false);
  return { project_id, agent_id, room_id, requests, effects, turns };
}

try {
  await new Promise((resolve, reject) => model.once("error", reject).listen(0, "127.0.0.1", resolve));
  await boot(python, "python");
  const result = await (profile === "agent-room" ? chatRoundTrip()
    : profile === "subject-project" ? projectRoundTrip() : approvalRoundTrip());
  expect(launches[0].generation).toBe(launches[2].generation);
  await stop();
  await writeFile(join(root, "switch.json"), JSON.stringify({ profile, launches, ...result }, null, 2));
} finally {
  if (existsSync(current)) await command("stop");
  await browser.close();
  model.close();
}
