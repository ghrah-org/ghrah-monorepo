import { expect, test } from "@playwright/test";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { start, writeAgentconfManifest } from "./observer-runtime.ts";

test("Room 只接收本项目的 Agent，重启与重新加入保留同一 Room 分支", async ({
  page,
  request,
}) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-room-members-"));
  const socket = join(directory, "control.sock");
  let runtime: Awaited<ReturnType<typeof start>> | undefined;

  try {
    const manifest = await writeAgentconfManifest(
      directory,
      join(directory, "agentconf.db"),
    );
    runtime = await start(manifest, socket);
    const post = (path: string, data: object) =>
      request.post(`${runtime!.url}/api/subject/${path}`, { data });
    async function call(path: string, data: object) {
      const response = await post(path, data);
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }

    const { project_id } = await call("project/project-create", {
      request_id: "project",
      name: "甲",
    });
    const foreign = await call("project/project-create", {
      request_id: "other",
      name: "乙",
    });
    const template = await call("agent-templates/create", {
      request_id: "template",
      config: { metadata: { namespace: "test", name: "member" } },
    });
    const { agent_id } = await call("project/project-agent-create", {
      request_id: "agent",
      project_id,
      name: "成员",
      template_id: template.template_id,
      template_revision: 1,
      abilities: [],
    });
    const room = await call("project/room-create", {
      request_id: "room",
      project_id,
      name: "讨论",
    });
    const second = await call("project/room-create", {
      request_id: "second",
      project_id,
      name: "复盘",
    });
    const otherRoom = await call("project/room-create", {
      request_id: "other-room",
      project_id: foreign.project_id,
      name: "另一项目",
    });
    const scope = { project_id, room_id: room.room_id };
    const member = { ...scope, agent_id };
    const read = (include_removed = false) =>
      call("project/room-member-list", { ...scope, include_removed });
    const add = (expected_revision: number) =>
      call("project/room-member-add", { ...member, expected_revision });

    expect(
      (
        await post("project/room-member-list", {
          project_id: foreign.project_id,
          room_id: room.room_id,
        })
      ).status(),
    ).toBe(404);
    expect(
      (
        await post("project/room-member-add", {
          project_id: foreign.project_id,
          room_id: otherRoom.room_id,
          agent_id,
          expected_revision: 0,
        })
      ).status(),
    ).toBe(404);
    await page.goto(runtime.url);
    await page.getByRole("button", { name: "甲", exact: true }).click();
    await page.getByRole("button", { name: "Room 管理", exact: true }).click();
    const roomRow = page
      .getByRole("region", { name: "Room 管理" })
      .getByRole("listitem")
      .filter({
        has: page.getByRole("heading", { name: "讨论", exact: true }),
      });
    await roomRow.getByText("Room 成员", { exact: true }).click();
    await roomRow.getByLabel("项目内 Agent").selectOption(agent_id);
    const joined = page.waitForResponse((response) =>
      response.url().endsWith("/room-member-add"),
    );
    await roomRow
      .getByRole("button", { name: "加入 Room", exact: true })
      .click();
    const response = await joined;
    expect(response.ok(), await response.text()).toBe(true);
    const first = await response.json();
    await expect(roomRow.getByRole("list", { name: "当前成员" })).toContainText(
      "成员",
    );
    expect(first).toMatchObject({
      room_id: room.room_id,
      agent_id,
      active: true,
      revision: 1,
    });
    expect(first).not.toHaveProperty("session_id");
    expect(first.default_branch_id).toMatch(/^[a-f0-9]{32}$/);
    expect(await add(1)).toEqual(first);
    expect((await read()).items).toEqual([
      {
        agent_id,
        default_branch_id: first.default_branch_id,
        archived: false,
        name: "成员",
        active: true,
      },
    ]);
    const catalog = await call("project/room-list", {
      project_id, include_member_summary: true, limit: 1,
    });
    expect(catalog.items).toHaveLength(1);
    const nextPage = await call("project/room-list", {
      project_id, include_member_summary: true, cursor: catalog.next_cursor, limit: 1,
    });
    const summaries = [...catalog.items, ...nextPage.items];
    expect(summaries.find((record) => record.room_id === room.room_id)?.member_summary).toEqual({
      count: 1, preview: [{ agent_id, name: "成员" }],
    });
    expect(summaries.find((record) => record.room_id === second.room_id)?.member_summary)
      .toEqual({ count: 0, preview: [] });
    const shared = await call("project/room-member-add", {
      ...member,
      room_id: second.room_id,
      expected_revision: 0,
    });
    expect(shared.default_branch_id).toBe(first.default_branch_id);

    const removed = page.waitForResponse((response) =>
      response.url().endsWith("/room-member-remove"),
    );
    await roomRow
      .getByRole("button", { name: "移除 成员", exact: true })
      .click();
    const removal = await removed;
    expect(removal.ok(), await removal.text()).toBe(true);
    expect(await removal.json()).toEqual({
      ...first,
      active: false,
      revision: 2,
    });
    await expect(roomRow.getByText("暂无成员", { exact: true })).toBeVisible();
    expect((await read()).items).toEqual([]);
    expect((await read(true)).items).toMatchObject([
      { default_branch_id: first.default_branch_id, active: false },
    ]);

    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    expect(await add(2)).toEqual({ ...first, revision: 3 });
    await call("project/room-archive", { ...scope, expected_revision: 3 });
    const archived = await post("project/room-member-remove", {
      ...member,
      expected_revision: 4,
    });
    expect(await archived.json()).toMatchObject({ error: "ROOM_ARCHIVED" });
    expect((await read()).items).toMatchObject([
      { default_branch_id: first.default_branch_id, active: true },
    ]);

    await page.goto(runtime.url);
    await page.getByRole("button", { name: "甲", exact: true }).click();
    await page.getByRole("button", { name: "Agent 管理", exact: true }).click();
    const agentList = page.getByRole("list", { name: "项目 Agent" });
    const card = agentList.getByRole("button", { name: "成员", exact: true });
    await card.click();
    const removeAgent = page.getByRole("button", { name: "永久删除 Agent", exact: true });
    page.once("dialog", (dialog) => dialog.dismiss());
    await removeAgent.click();
    await expect(card).toBeVisible();
    page.once("dialog", (dialog) => dialog.accept());
    await removeAgent.click();
    await expect(card).toHaveCount(0);
    expect((await read(true)).items).toEqual([]);
    const secondMembers = await call("project/room-member-list", {
      project_id, room_id: second.room_id, include_removed: true,
    });
    expect(secondMembers.items).toEqual([]);
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});


test("Room 入会引用已有分支，多个 Room 共用 Core 链头", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-room-join-"));
  let runtime: Awaited<ReturnType<typeof start>> | undefined;
  try {
    runtime = await start(await writeAgentconfManifest(directory, join(directory, "agentconf.db")),
      join(directory, "control.sock"));
    const url = runtime.url;
    async function call(action: string, data: object) {
      const response = await request.post(url + "/api/" + action, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }
    const project = (action: string, data: object) => call("subject/project/" + action, data);
    const { project_id } = await project("project-create", { request_id: "project", name: "入会项目" });
    const { template_id } = await call("subject/agent-templates/create", {
      request_id: "template", config: { metadata: { namespace: "e2e", name: "member" } },
    });
    const { agent_id } = await project("project-agent-create", {
      project_id, template_id, template_revision: 1, request_id: "agent", name: "新成员", abilities: [],
    });
    const id = { project_id, agent_id };
    const prepared = await project("project-agent-branch-create", {
      ...id, name: "已准备的独立分支", request_id: "prepared",
    });
    const { room_id } = await project("room-create", { project_id, name: "接入测试", request_id: "room" });
    await page.goto(url);
    await page.getByRole("button", { name: "入会项目", exact: true }).click();
    await page.getByRole("button", { name: "Room 管理", exact: true }).click();
    const row = page.getByRole("region", { name: "Room 管理" }).getByRole("listitem")
      .filter({ has: page.getByRole("heading", { name: "接入测试" }) });
    await row.getByText("Room 成员", { exact: true }).click();
    await row.getByLabel("项目内 Agent").selectOption(agent_id);
    await row.getByLabel("加入时使用分支").selectOption(prepared.branch_id);
    await row.getByRole("button", { name: "加入 Room" }).click();
    await expect(row.getByRole("list", { name: "当前成员" })).toContainText("新成员");
    const sent = await call("project-room/messages", {
      ...id, room_id, text: "发往接入分支", client_request_id: "room-message",
    });
    expect(sent.branch_head).toEqual({ branch_id: prepared.branch_id, head_node_id: prepared.head_node_id });

    const next = await project("room-create", { project_id, name: "另一个 Room", request_id: "next" });
    const named = await project("room-member-add", {
      ...id, room_id: next.room_id, expected_revision: 0, branch_id: prepared.branch_id,
    });
    expect(named.default_branch_id).toBe(prepared.branch_id);
    const firstDirectory = await project("project-agent-branch-directory", { ...id, room_id });
    const secondDirectory = await project("project-agent-branch-directory", { ...id, room_id: next.room_id });
    expect(firstDirectory.items).toEqual(secondDirectory.items);
    expect(secondDirectory.items).toHaveLength(2);
    expect(secondDirectory.items).toContainEqual(expect.objectContaining({
      branch_id: prepared.branch_id, head_node_id: prepared.head_node_id,
    }));
    const other = await call("project-room/messages", {
      ...id, room_id: next.room_id, branch_id: prepared.branch_id,
      text: "从另一个 Room 发往同一分支", client_request_id: "another-message",
    });
    expect(other.branch_head).toEqual(sent.branch_head);
    expect((await call("project-room/transcript", { project_id, room_id })).turns)
      .toMatchObject([{ text: "发往接入分支" }]);
    expect((await call("project-room/transcript", { project_id, room_id: next.room_id })).turns)
      .toMatchObject([{ text: "从另一个 Room 发往同一分支" }]);
    const archive = await request.post(url + "/api/subject/project/project-agent-branch-update", {
      data: { ...id, branch_id: prepared.branch_id, archive: true },
    });
    expect(await archive.json()).toMatchObject({ error: "BRANCH_DEFAULT" });
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
