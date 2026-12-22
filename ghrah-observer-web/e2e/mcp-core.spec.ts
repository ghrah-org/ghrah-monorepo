import { expect, test } from "@playwright/test";
import { execFile } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import { root, start, writeAgentconfManifest } from "./observer-runtime.ts";

const execute = promisify(execFile);
const firstKey = "fixture-mcp-first";
const secondKey = "fixture-mcp-rotated";

test("页面保存的 MCP 服务可安装和授权调用，轮换后需重新装配", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-mcp-core-"));
  const database = join(directory, "config.db");
  const calls: { method: string; authorization: string | undefined; url: string | undefined }[] = [];
  const upstream = createServer(async (incoming, response) => {
    let body = "";
    for await (const chunk of incoming) body += chunk;
    if (incoming.method !== "POST") {
      response.writeHead(405).end();
      return;
    }
    const { method, id, params } = JSON.parse(body);
    calls.push({ method, authorization: incoming.headers.authorization, url: incoming.url });
    if (id === undefined) {
      response.writeHead(202).end();
      return;
    }
    const results = {
      initialize: () => ({
        protocolVersion: params.protocolVersion, capabilities: { tools: {} },
        serverInfo: { name: "fixture", version: "1" },
      }),
      "tools/list": () => ({
        tools: [{
          name: "proof", description: "返回本地测试结果", inputSchema: { type: "object" },
          annotations: { readOnlyHint: true },
        }],
      }),
      "tools/call": () => ({ content: [{ type: "text", text: "本地工具回复" }] }),
    };
    response.setHeader("Content-Type", "application/json");
    response.end(JSON.stringify({ jsonrpc: "2.0", id, result: results[method as keyof typeof results]() }));
  });
  let runtime: Awaited<ReturnType<typeof start>> | undefined;
  try {
    await new Promise<void>((resolve, reject) => upstream.once("error", reject).listen(0, "127.0.0.1", resolve));
    const address = upstream.address();
    if (!address || typeof address === "string") throw new Error("缺少测试服务地址");
    const manifest = await writeAgentconfManifest(directory, database);
    const config = await readFile(manifest, "utf8");
    await writeFile(manifest, config.replace(
      "[settings.core-abilities]\n", '[settings.core-abilities]\nmcp_readonly = { loopback = ["proof"] }\n',
    ));
    runtime = await start(manifest, join(directory, "control.sock"));
    const url = runtime.url;
    await page.goto(url);
    const menu = page.locator(".project-profile .instance-menu-trigger");
    await menu.click();
    await page.getByRole("menuitem", { name: "模型与 MCP 管理" }).click();
    const settings = page.getByRole("dialog", { name: "实例设置", exact: true });
    await settings.getByRole("tab", { name: "MCP", exact: true }).click();
    await settings.getByRole("tab", { name: "MCP 提供商" }).click();
    await settings.getByRole("button", { name: "新建 MCP 提供商" }).click();
    const provider = settings.getByRole("dialog", { name: "MCP 提供商详情" });
    await provider.getByLabel("名称", { exact: true }).fill("回环共享认证");
    await provider.getByLabel("密钥", { exact: true }).fill(firstKey);
    await provider.getByLabel("配置默认绑定").check();
    await provider.getByRole("button", { name: "保存", exact: true }).click();
    await expect(provider.getByText("已保存。", { exact: true })).toBeVisible();
    await provider.getByRole("button", { name: "关闭详情" }).click();

    await settings.getByRole("tab", { name: "MCP 服务" }).click();
    await settings.getByRole("button", { name: "新建 MCP 服务" }).click();
    const server = settings.getByRole("dialog", { name: "MCP 服务详情" });
    await server.getByLabel("名称", { exact: true }).fill("loopback");
    await server.getByLabel("MCP 地址").fill(`http://127.0.0.1:${address.port}/mcp?token=fixture-query`);
    await server.getByLabel("认证方式").selectOption("provider");
    await server.getByLabel("MCP 提供商").selectOption({ label: "回环共享认证" });
    await server.getByRole("button", { name: "保存", exact: true }).click();
    await expect(server.getByText("已保存。", { exact: true })).toBeVisible();
    await server.getByRole("button", { name: "静态解析" }).click();
    const preview = server.getByRole("region", { name: "静态解析结果" });
    await expect(preview).toContainText("Authorization");
    await expect(preview).not.toContainText(/fixture-(mcp|query)/);
    expect(calls).toHaveLength(0);
    await server.getByRole("button", { name: "关闭详情" }).click();

    const zip = join(directory, "mcp-loopback.zip");
    await execute(join(root, ".venv/bin/python"), ["-c", `
import sys
from zipfile import ZipFile

with ZipFile(sys.argv[1], "w") as archive:
    archive.writestr("ability.yaml", """format: ghrah.ability-definition
schema_version: "2"
origin: mcp
identity: {namespace: mcp, name: loopback, version: 1.0.0}
title: 回环工具
description: 端到端验收工具
mcp: {server: loopback}
""")
`, zip]);
    function post(path: string, data: object = {}) {
      return request.post(url + "/api/" + path, { data });
    }
    async function json(path: string, data: object = {}) {
      const reply = await post(path, data);
      expect(reply.ok(), await reply.text()).toBe(true);
      return reply.json();
    }
    const archive = await readFile(zip);
    function upload() {
      return request.post(url + "/api/core/ability/catalog-import", {
        multipart: { file: { name: "mcp-loopback.zip", mimeType: "application/zip", buffer: archive } },
      });
    }
    const installed = await upload();
    expect(installed.ok(), await installed.text()).toBe(true);
    expect(calls.some(({ method }) => method === "tools/list")).toBe(true);
    expect(new Set(calls.map(({ authorization }) => authorization))).toEqual(new Set(["Bearer " + firstKey]));

    const { project_id } = await json("subject/project/project-create", { request_id: "mcp-test", name: "MCP 项目" });
    const { template_id } = await json("subject/agent-templates/create", {
      request_id: "mcp-template",
      config: { metadata: { namespace: "test", name: "mcp", title: "MCP 模板" } },
    });
    const { agent_id } = await json("subject/project/project-agent-create", {
      project_id, template_id, template_revision: 1, request_id: "mcp-agent", name: "MCP Agent", abilities: [],
    });
    const ref = { package: "mcp.loopback", version: "1.0.0", member: "proof" };
    expect(await json("core/ability/ability-inspect", { agent_id, ref }))
      .toMatchObject({ allowed: false, declarable: true, managed_executor_registered: true });
    expect(await json("core/ability/ability-grant", { agent_id, ref })).toMatchObject({ allowed: true });

    await settings.getByRole("tab", { name: "MCP 提供商" }).click();
    await settings.getByRole("button", { name: "回环共享认证", exact: true }).click();
    await provider.getByLabel("密钥", { exact: true }).fill(secondKey);
    await provider.getByRole("button", { name: "保存", exact: true }).click();
    await expect(provider.getByText("已保存。", { exact: true })).toBeVisible();
    const before = calls.length;
    const stale = await upload();
    expect(stale.status()).toBe(409);
    const rejected = await stale.text();
    expect(JSON.parse(rejected)).toMatchObject({ error: "MCP_CONFIG_CHANGED" });
    expect(rejected).not.toMatch(/fixture-(mcp|query)/);
    expect(calls).toHaveLength(before);
    await json("core/ability/catalog-reload");
    const reinstalled = await upload();
    expect(reinstalled.ok(), await reinstalled.text()).toBe(true);
    expect(new Set(calls.slice(before).map(({ authorization }) => authorization))).toEqual(new Set(["Bearer " + secondKey]));
    expect(calls.every(({ url }) => url === "/mcp?token=fixture-query")).toBe(true);
    expect(runtime.logs()).not.toMatch(/fixture-(mcp|query)/);

    await runtime.stop();
    runtime = undefined;
    const beforeCalls = calls.length;
    const result = await execute(join(root, ".venv/bin/python"), ["-c", `
import asyncio
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from sys import argv

from agentconf import AgentsConfig
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.ability.system_entries import EXECUTE_TOOL
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.ability_management.ability_api import AbilityApi
from ghrah.ability_management.ability_settings import mcp_tools

async def check():
    directory, database, agent_id, previous_key = argv[1:]
    directory = Path(directory)
    mcp = mcp_tools({"agentconf_db_path": database, "mcp_readonly": {"loopback": ["proof"]}})
    ref = ToolRef("mcp.loopback", "1.0.0", "proof")
    with (
        open_core(directory / "core/core.sqlite3") as core,
        closing(AbilityLibrary(core, directory / "installed", core_tools, mcp=mcp)) as library,
    ):
        run = core.agents.attach_run(agent_id, "mcp-e2e")
        for entry in (EXECUTE_TOOL, ToolRef("ghrah.core", "0.1.0", "conversation")):
            core.abilities.grant(agent_id, entry)
        branch, _ = core.contexts.create_branch(agent_id, "MCP 受管验证", "mcp-e2e")
        target = BranchTarget(agent_id, branch["branch_id"])

        async def turn(key, expected):
            class Model:
                managed_tool_calls = supports_tool_calls = supports_conversation = True

                async def step_for_turn(self, inputs, tools, step_id):
                    assert [tool.ref for tool in tools] == [EXECUTE_TOOL]
                    if isinstance(inputs[-1], Message):
                        request = ToolCall(key, EXECUTE_TOOL.member, {"ref": asdict(ref), "arguments": {}})
                        return MeteredReply(step_id, "browser", "test", None, None, None, (request,))
                    assert inputs[-1] == ToolResult(key, expected), inputs[-1]
                    return "完成"

            core.messages.accept_external("viewer", target, Submission(key, "验证 MCP"))
            result = await core.run_claim(core.claim_next(run, 1), Model(), TurnSignal())
            assert result.reply.text == "完成"

        await turn("first", {"content": "本地工具回复"})
        with AgentsConfig(database) as client:
            provider = client.get_mcp_provider("回环共享认证")
            client.update_mcp_provider(
                provider.name, expected_id=provider.id, expected_revision=provider.revision, api_key=previous_key
            )
        await turn("stale", {"error": "MCP_CONFIG_CHANGED"})
        assert AbilityApi(core, library).catalog_reload().reported_effect == "EFFECT_OCCURRED"
        await turn("refreshed", {"content": "本地工具回复"})
        core.abilities.revoke(agent_id, ref)
        await turn("revoked", {"error": "ABILITY_DENIED"})

asyncio.run(check())
`, directory, database, agent_id, firstKey]);
    expect(result.stderr).not.toMatch(/fixture-(mcp|query)/);
    expect(calls.slice(beforeCalls).filter(({ method }) => method === "initialize")).toHaveLength(2);
    expect(calls.filter(({ method }) => method === "tools/call")).toEqual([
      { method: "tools/call", authorization: "Bearer " + secondKey, url: "/mcp?token=fixture-query" },
      { method: "tools/call", authorization: "Bearer " + firstKey, url: "/mcp?token=fixture-query" },
    ]);
  } finally {
    try { if (runtime) await runtime.stop(); }
    finally {
      if (upstream.listening) await new Promise<void>((resolve) => upstream.close(() => resolve()));
      await rm(directory, { recursive: true, force: true });
    }
  }
});
