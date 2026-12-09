import { expect, test } from "@playwright/test";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { start, writeAgentconfManifest } from "./observer-runtime.ts";

test("中间栏创建并打开 Room，标签按项目隔离，关闭时激活相邻标签", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-room-workspace-"));
  let runtime: Awaited<ReturnType<typeof start>> | undefined;

  try {
    const manifest = await writeAgentconfManifest(directory, join(directory, "agentconf.db"));
    runtime = await start(manifest, join(directory, "control.sock"));

    async function call(action: string, data: object) {
      const response = await request.post(`${runtime!.url}/api/subject/project/${action}`, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }

    const first = await call("project-create", { request_id: "first", name: "项目甲" });
    const second = await call("project-create", { request_id: "second", name: "项目乙" });
    const shared = await call("room-create", {
      project_id: first.project_id, request_id: "shared-a", name: "同名讨论",
    });
    const other = await call("room-create", {
      project_id: second.project_id, request_id: "shared-b", name: "同名讨论",
    });
    await call("room-create", {
      project_id: second.project_id, request_id: "other-b", name: "仅乙可见",
    });

    await page.goto(runtime.url);
    const projects = page.getByRole("navigation", { name: "项目列表" });
    const sidebar = page.getByRole("region", { name: "Room 导航" });
    const tabs = page.getByRole("tablist", { name: "工作台标签页" });
    const chat = page.getByRole("region", { name: "Project Room 聊天" });
    const selectProject = (name: string) => projects.getByRole("button", { name, exact: true }).click();
    const open = (name: string) => sidebar.locator(".room-list-row").filter({ hasText: name });

    await expect(sidebar.getByRole("button", { name: "+ 创建", exact: true })).toBeDisabled();
    await selectProject("项目甲");
    await expect(open("同名讨论")).toBeVisible();
    await expect(open("仅乙可见")).toHaveCount(0);
    await open("同名讨论").click();
    await open("同名讨论").click();
    await expect(tabs.getByRole("tab", { name: "同名讨论", exact: true })).toHaveCount(1);
    await expect(chat.getByRole("heading", { name: "同名讨论" })).toBeVisible();
    await expect(page).toHaveURL(new RegExp(`room=${shared.room_id}$`));

    const add = sidebar.getByRole("button", { name: "+ 创建", exact: true });
    await add.click();
    const field = sidebar.getByRole("textbox", { name: "新 Room 名称" });
    await expect(field).toBeFocused();
    await field.press("Escape");
    await expect(add).toBeFocused();
    await add.click();
    await field.fill("a".repeat(161));
    await field.press("Enter");
    await expect(sidebar.getByRole("alert")).toHaveText("请检查填写的内容。");
    await expect(field).toHaveValue("a".repeat(161));
    await field.fill("甲的新 Room");
    const response = page.waitForResponse((event) => event.url().endsWith("/room-create") && event.ok());
    await field.press("Enter");
    const created = await (await response).json();
    await expect(tabs.getByRole("tab", { name: "甲的新 Room" })).toHaveAttribute("aria-selected", "true");
    await expect(page).toHaveURL(new RegExp(`room=${created.room_id}$`));
    await expect(open("甲的新 Room")).toBeVisible();

    let release = () => {};
    let accepted = () => {};
    const reply = new Promise<void>((resolve) => { release = resolve; });
    const persisted = new Promise<void>((resolve) => { accepted = resolve; });
    await page.route("**/api/subject/project/room-create", async (route) => {
      const response = await route.fetch();
      accepted();
      await reply;
      await route.fulfill({ response });
    }, { times: 1 });
    try {
      await add.click();
      await field.fill("甲的迟到回执");
      await field.press("Enter");
      await persisted;
      await selectProject("项目乙");
      await expect(open("仅乙可见")).toBeVisible();
      await selectProject("项目甲");
    } finally {
      release();
    }
    await expect(open("甲的迟到回执")).toBeVisible();
    await expect(tabs.getByRole("tab", { name: "甲的迟到回执" })).toHaveCount(0);
    await expect(tabs.getByRole("tab", { name: "甲的新 Room" })).toHaveAttribute("aria-selected", "true");

    await selectProject("项目乙");
    await expect(open("仅乙可见")).toBeVisible();
    await expect(open("甲的新 Room")).toHaveCount(0);
    await expect(chat.getByRole("heading", { name: "甲的新 Room" })).toBeVisible();
    await open("同名讨论").click();
    const same = tabs.getByRole("tab", { name: "同名讨论", exact: true });
    await expect(same).toHaveCount(2);
    await expect(page).toHaveURL(new RegExp(`room=${other.room_id}$`));

    await same.last().press("ArrowLeft");
    const createdTab = tabs.getByRole("tab", { name: "甲的新 Room" });
    await expect(createdTab).toBeFocused();
    await expect(projects.getByRole("button", { name: "项目甲", exact: true })).toHaveAttribute("aria-pressed", "true");
    await createdTab.press("Delete");
    await expect(createdTab).toHaveCount(0);
    await expect(same.last()).toHaveAttribute("aria-selected", "true");
    await expect(projects.getByRole("button", { name: "项目乙", exact: true })).toHaveAttribute("aria-pressed", "true");

    await page.getByRole("button", { name: "收起 Room 侧栏" }).click();
    await expect(sidebar).toBeHidden();
    await page.reload();
    await expect(chat.getByRole("heading", { name: "同名讨论" })).toBeVisible();
    await expect(page.getByRole("button", { name: "展开 Room 侧栏" })).toBeVisible();
    await page.getByRole("button", { name: "展开 Room 侧栏" }).click();
    await page.setViewportSize({ width: 390, height: 680 });
    await page.emulateMedia({ colorScheme: "dark" });
    await expect(open("仅乙可见")).toBeVisible();
    expect(await page.locator(".subject-project").evaluate((element) => element.scrollWidth)).toBe(390);
    await expect(chat.getByLabel("消息", { exact: true })).toBeInViewport();
    await sidebar.getByRole("button", { name: "同名讨论 的操作", exact: true }).click();
    await sidebar.getByRole("button", { name: "管理 Room", exact: true }).click();
    const drawer = page.getByRole("dialog", { name: "Room 详情" });
    await expect(drawer).toBeVisible();
    const tab = tabs.getByRole("tab", { name: "同名讨论", selected: true });
    const title = drawer.getByRole("heading", { name: "Room 详情" });
    await expect(drawer).toHaveCSS("background-color", "rgb(16, 19, 18)");
    await expect(tab).toHaveCSS("font-size", "14px");
    const override = await page.addStyleTag({ content: `:root {
      --ghrah-ui-color-canvas: #17223a;
      --ghrah-ui-font-size-body: 1rem;
      --ghrah-ui-font-size-section-title: 1.125rem;
      --ghrah-ui-space-text-6: 1em;
    }` });
    await expect(drawer).toHaveCSS("background-color", "rgb(23, 34, 58)");
    await expect(tab).toHaveCSS("font-size", "16px");
    await expect(tab).toHaveCSS("padding-inline-start", "16px");
    await expect(title).toHaveCSS("font-size", "18px");
    await override.evaluate((element) => element.remove());
    await drawer.getByRole("button", { name: "归档 Room", exact: true }).click();
    const confirm = page.getByRole("dialog", { name: "归档 Room" });
    await confirm.getByRole("button", { name: "确认归档" }).click();
    await expect(drawer).toBeHidden();
    await expect(tabs.getByRole("tab", { name: "同名讨论", exact: true })).toHaveAttribute("title", "同名讨论 · 项目甲");
    await selectProject("项目乙");
    await expect(open("同名讨论")).toHaveCount(0);
    await page.getByRole("navigation", { name: "项目管理视图" }).getByRole("button", { name: "Room 管理", exact: true }).click();
    const archived = page.getByRole("region", { name: "Room 管理" }).getByRole("listitem").filter({ hasText: "同名讨论" });
    await archived.getByRole("button", { name: "打开聊天" }).click();
    await expect(chat.getByLabel("消息", { exact: true })).toBeDisabled();
    await chat.getByRole("button", { name: "详情", exact: true }).click();
    await drawer.getByRole("button", { name: "恢复 Room", exact: true }).click();
    await drawer.getByRole("button", { name: "关闭 Room 详情" }).click();
    await expect(chat.getByLabel("消息", { exact: true })).toBeEnabled();
    await expect(open("同名讨论")).toBeVisible();
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});


test("重新打开时恢复项目和跨项目标签，Room 链接可激活指定标签", async ({ page, context, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-workspace-restore-"));
  const socket = join(directory, "control.sock");
  let runtime: Awaited<ReturnType<typeof start>> | undefined;

  try {
    const manifest = await writeAgentconfManifest(directory, join(directory, "agentconf.db"));
    runtime = await start(manifest, socket);
    const home = new URL(runtime.url);
    const source = await readFile(manifest, "utf8");
    await writeFile(manifest, source.replace("[settings.observer]\n", `[settings.observer]\nport = ${home.port}\n`));

    async function create(action: string, data: object) {
      const response = await request.post(new URL(`/api/subject/project/${action}`, home).href, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }

    const first = await create("project-create", { request_id: "first", name: "项目甲" });
    await create("project-create", { request_id: "second", name: "项目乙" });
    const discussion = await create("room-create", {
      project_id: first.project_id, request_id: "room", name: "项目讨论",
    });

    await page.goto(home.href);
    await page.getByRole("button", { name: "项目甲", exact: true }).click();
    const room = page.locator(".room-list-row").filter({ hasText: "项目讨论" });
    await expect(room).toBeVisible();
    await expect(page.getByRole("tab")).toHaveCount(0);
    await room.click();
    await expect(page).toHaveURL(new RegExp(`room=${discussion.room_id}$`));
    const roomUrl = page.url();
    const sideProject = page.getByRole("button", { name: "项目乙", exact: true });
    await sideProject.click();
    await page.reload();
    await expect(sideProject).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByRole("tab", { name: "项目讨论" })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByRole("region", { name: "Project Room 聊天" })).toBeVisible();

    const views = page.getByRole("navigation", { name: "项目管理视图" });
    await views.getByRole("button", { name: "Workspace 管理", exact: true }).click();
    await expect(page).toHaveURL(home.href);
    await expect(page.getByRole("region", { name: "Workspace 管理" })).toBeVisible();
    await page.close();
    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    expect(runtime.url).toBe(home.origin);

    const reopened = await context.newPage();
    await reopened.goto(home.href);
    const tabs = reopened.getByRole("tablist", { name: "工作台标签页" });
    await expect(tabs.getByRole("tab")).toHaveCount(2);
    await expect(tabs.getByRole("tab", { name: "项目讨论" })).toHaveAttribute("title", "项目讨论 · 项目甲");
    await expect(tabs.getByRole("tab", { name: "Workspace 管理" })).toHaveAttribute("aria-selected", "true");
    await expect(reopened.getByRole("button", { name: "项目乙", exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(reopened.getByRole("region", { name: "Workspace 管理" })).toBeVisible();

    await reopened.goto(roomUrl);
    await expect(tabs.getByRole("tab")).toHaveCount(2);
    await expect(tabs.getByRole("tab", { name: "项目讨论" })).toHaveAttribute("aria-selected", "true");
    await expect(reopened.getByRole("button", { name: "项目甲", exact: true })).toHaveAttribute("aria-pressed", "true");

    const missingRoom = new URL(roomUrl);
    missingRoom.searchParams.set("room", "0".repeat(32));
    await reopened.goto(missingRoom.href);
    await expect(tabs.getByRole("tab", { name: "Workspace 管理" })).toHaveAttribute("aria-selected", "true");
    await expect(tabs.getByRole("tab")).toHaveCount(2);
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
