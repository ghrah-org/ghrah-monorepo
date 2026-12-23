import { expect, test } from "@playwright/test";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { root, start } from "./observer-runtime.ts";

const probe = fileURLToPath(new URL("fixtures/probe/", import.meta.url));

test("Project 根节点管理直属 Room 与 Workspace，切换项目和重启后仍按归属读取", async ({
  page, request,
}) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-subject-"));
  const socket = join(directory, "control.sock");
  let runtime;
  try {
    const allowed = join(directory, "allowed");
    const original = join(allowed, "original");
    const shared = join(allowed, "shared");
    const protectedDir = join(allowed, "protected");
    const outside = join(directory, "outside");
    await Promise.all([original, shared, protectedDir, outside].map((path) => mkdir(path, { recursive: true })));
    const note = join(shared, "keep.txt");
    await writeFile(note, "保留目录内容");
    const sample = await readFile(join(root, "examples/subject-project.toml"), "utf8");
    const manifest = join(directory, "test.toml");
    const configured = sample.replaceAll("../ghrah-", `${root}ghrah-`)
      .replace('".ghrah-data/subject-project"', JSON.stringify(join(directory, "subject-data")))
      .replace("[settings.subject]\n",
        `[settings.subject]\nworkspace_roots = ${JSON.stringify([join(allowed, "旧根已删除")])}\nworkspace_protected_roots = ${JSON.stringify([protectedDir])}\n`)
      .replace(`"${root}ghrah-subject/component.toml",`,
        `"${root}ghrah-subject/component.toml", ${JSON.stringify(join(probe, "component.toml"))},`)
      .replace('subject = "ghrah-subject/web/dist"',
        `subject = "ghrah-subject/web/dist"\nprobe = ${JSON.stringify(probe)}

[settings.observer.placements.probe]
parent = "subject"
slot = "project"`);
    await writeFile(manifest, configured + `
[[access]]
subject = "probe"
resource = "observer"
actions = ["register"]

[[access]]
subject = "observer"
resource = "probe"
actions = ["read"]
`);
    runtime = await start(manifest, socket);
    await expect.poll(() => runtime?.logs().split("workspace_roots 已退役").length).toBe(2);
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto(runtime.url);
    const manager = page.getByRole("region", { name: "Project 管理" });
    const navigation = manager.getByRole("navigation", { name: "项目列表" });
    const views = manager.getByRole("navigation", { name: "项目管理视图" });
    const create = page.getByRole("dialog", { name: "创建项目" });
    const detail = manager.getByRole("region", { name: "项目详情" });
    const danger = manager.getByRole("region", { name: "危险区域" });
    const rooms = manager.getByRole("region", { name: "Room 管理" });
    const workspaces = manager.getByRole("region", { name: "Workspace 管理" });
    const catalog = await (await request.get(`${runtime.url}/observer/directory`)).json();
    expect((await request.get(`${runtime.url}/api/subject/instance-storage`)).status()).toBe(404);
    expect(catalog).toMatchObject({ schema: 1, epoch: expect.stringMatching(/^[a-f0-9]{32}$/), revision: expect.any(Number) });
    expect(catalog.nodes).toEqual([{
      component: "subject", publication: expect.stringMatching(/^[a-f0-9]{32}$/),
      id: "project.management", owner: expect.any(String), slot: "main",
      module: expect.stringMatching(/^\/components\/subject\/project-[0-9a-f]{64}\.js$/),
    }]);
    await navigation.getByRole("button", { name: "新建项目" }).click();
    await expect(create.getByRole("textbox", { name: "新项目名称" })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(create).toBeHidden();
    await navigation.getByRole("button", { name: "新建项目" }).click();
    await create.getByRole("textbox", { name: "新项目名称" }).fill("甲项目");
    await create.getByRole("button", { name: "创建项目", exact: true }).click();
    await expect(detail.getByRole("heading", { name: "甲项目" })).toBeVisible();
    await expect(create).toBeHidden();
    await expect(navigation.getByRole("button", { name: "甲项目" })).toHaveAttribute("aria-pressed", "true");
    await test.step("Project 在亮暗模式下消费独立主题，并响应变量覆盖", async () => {
      const theme = await request.get(new URL("/shell/theme.css", page.url()).href);
      await expect(theme).toBeOK();
      expect(theme.headers()["content-type"]).toContain("text/css");
      expect(await theme.text()).toBe(await readFile(join(root, "ghrah-web-style/dist/theme.css"), "utf8"));

      const workspace = manager.locator(".project-workspace");
      const profileControl = manager.locator(".instance-profile-control");
      const navItem = views.getByRole("button", { name: "项目设置" });
      const name = profileControl.locator(".instance-display-name");
      const field = detail.getByRole("textbox", { name: "项目描述" });
      await expect(workspace).toHaveCSS("background-color", "rgb(252, 250, 244)");
      await expect(profileControl).toHaveCSS("background-color", "rgb(252, 250, 244)");
      await expect(name).toHaveCSS("font-size", "14px");
      await expect(field).toHaveCSS("font-size", "13px");
      await expect(field).toHaveCSS("padding-inline-start", "9.75px");
      await expect(field).toHaveCSS("border-top-width", "1px");

      await page.emulateMedia({ colorScheme: "dark" });
      await expect(workspace).toHaveCSS("background-color", "rgb(16, 19, 18)");
      await expect(profileControl).toHaveCSS("background-color", "rgb(16, 19, 18)");
      await expect(field).toHaveCSS("border-top-color", "rgb(62, 68, 63)");

      const override = await page.addStyleTag({ content: `:root {
        --ghrah-ui-color-canvas: #ddeeff;
        --ghrah-ui-font-family: serif;
        --ghrah-ui-font-size-body: 1rem;
        --ghrah-ui-font-size-secondary: 0.9375rem;
        --ghrah-ui-border-width: 2px;
        --ghrah-ui-space-text-5: 0.75em;
        --ghrah-ui-space-text-6: 1em;
      }` });
      for (const element of [workspace, profileControl]) {
        await expect(element).toHaveCSS("background-color", "rgb(221, 238, 255)");
        await expect(element).toHaveCSS("border-top-width", "2px");
      }
      await profileControl.locator(".instance-menu-trigger").click();
      const menuItem = profileControl.getByRole("menuitem", { name: "用户设置" });
      for (const element of [navItem, name, menuItem]) {
        await expect(element).toHaveCSS("font-family", "serif");
        await expect(element).toHaveCSS("font-size", "16px");
      }
      await expect(navItem).toHaveCSS("padding-inline-start", "12px");
      await expect(field).toHaveCSS("font-family", "serif");
      await expect(field).toHaveCSS("font-size", "15px");
      await expect(field).toHaveCSS("border-top-width", "2px");
      await expect(field).toHaveCSS("padding-inline-start", "15px");
      await page.keyboard.press("Escape");
      await override.evaluate((element) => element.remove());
      await page.emulateMedia({ colorScheme: "light" });
    });
    await runtime.control("start", "probe");
    await expect(manager.getByText("选中项目：甲项目")).toBeVisible();
    const mounted = await (await request.get(`${runtime.url}/observer/directory`)).json();
    expect(mounted.nodes).toContainEqual(expect.objectContaining({
      id: "probe.main", slot: "project", parent: {
        id: "project.management", owner: catalog.nodes[0].owner,
      },
    }));
    await detail.getByRole("textbox", { name: "项目描述" }).fill("保留项目描述");
    await detail.getByRole("button", { name: "保存项目" }).click();

    await views.getByRole("button", { name: "Room 管理" }).click();
    await expect(detail).toBeHidden();
    await rooms.getByRole("textbox", { name: "新 Room 名称" }).fill("讨论");
    await rooms.getByRole("button", { name: "创建 Room" }).click();
    await expect(rooms.getByRole("heading", { name: "讨论" })).toBeVisible();
    await rooms.getByRole("textbox", { name: "Room 名称", exact: true }).fill("讨论室");
    await rooms.getByRole("button", { name: "保存 Room" }).click();
    await expect(rooms.getByRole("heading", { name: "讨论室" })).toBeVisible();

    await views.getByRole("button", { name: "Workspace 管理" }).click();
    await expect(workspaces.getByRole("region", { name: "允许的目录根" })).toHaveCount(0);
    const pathField = workspaces.getByRole("textbox", { name: "本地目录的绝对路径" });
    await workspaces.getByRole("textbox", { name: "新 Workspace 名称" }).fill("待关联");
    for (const path of [protectedDir, allowed]) {
      await pathField.fill(path);
      await workspaces.getByRole("button", { name: "关联目录" }).click();
      await expect(workspaces.getByRole("alert")).toContainText("目录与受保护的组件数据重叠");
      await expect(pathField).toHaveValue(path);
      await expect(workspaces.getByRole("textbox", { name: "新 Workspace 名称" })).toHaveValue("待关联");
    }
    for (const [name, path] of [["原目录", original], ["共享目录", shared], ["外部目录", outside]]) {
      await workspaces.getByRole("textbox", { name: "新 Workspace 名称" }).fill(name);
      await workspaces.getByRole("textbox", { name: "本地目录的绝对路径" }).fill(path);
      await workspaces.getByRole("button", { name: "关联目录" }).click();
      await expect(workspaces.getByRole("heading", { name })).toBeVisible();
    }
    const originalRow = workspaces.getByRole("listitem").filter({ hasText: "原目录" });
    await originalRow.getByRole("textbox", { name: "Workspace 名称", exact: true }).fill("开发目录");
    await originalRow.getByLabel("限制为只读").check();
    await originalRow.getByRole("button", { name: "保存 Workspace" }).click();
    await expect(workspaces.getByText("此 Workspace 只读", { exact: true })).toBeVisible();
    await expect(workspaces.getByRole("heading", { name: "开发目录" })).toBeVisible();
    const sharedRow = workspaces.getByRole("listitem").filter({ hasText: "共享目录" });
    await sharedRow.getByRole("button", { name: "设为默认" }).click();
    await expect(sharedRow.getByText("默认 Workspace", { exact: true })).toBeVisible();

    await navigation.getByRole("button", { name: "新建项目" }).click();
    await create.getByRole("textbox", { name: "新项目名称" }).fill("乙项目");
    await create.getByRole("button", { name: "创建项目", exact: true }).click();
    await expect(detail.getByRole("heading", { name: "乙项目" })).toBeVisible();
    await expect(manager.getByText("选中项目：乙项目")).toBeVisible();
    await views.getByRole("button", { name: "Room 管理" }).click();
    await expect(rooms.getByText("暂无 Room")).toBeVisible();
    await views.getByRole("button", { name: "Workspace 管理" }).click();
    await expect(workspaces.getByText("暂无 Workspace")).toBeVisible();
    await navigation.getByRole("button", { name: "甲项目", exact: true }).click();
    await views.getByRole("button", { name: "Room 管理" }).click();
    await rooms.getByRole("button", { name: "归档 Room" }).click();
    await expect(rooms.getByText("已归档", { exact: true })).toBeVisible();
    await views.getByRole("button", { name: "项目设置" }).click();
    await expect(detail.getByRole("button", { name: "归档项目" })).toHaveCount(0);
    await expect(danger.getByRole("button", { name: "永久删除 Project" })).toBeDisabled();
    await danger.getByRole("button", { name: "归档项目" }).click();
    await expect(danger.getByRole("button", { name: "恢复项目" })).toBeVisible();
    await views.getByRole("button", { name: "Room 管理" }).click();
    await expect(rooms.getByRole("button", { name: "恢复 Room" })).toHaveCount(0);
    await views.getByRole("button", { name: "项目设置" }).click();
    await danger.getByRole("button", { name: "恢复项目" }).click();
    await expect(danger.getByRole("button", { name: "归档项目" })).toBeVisible();
    await views.getByRole("button", { name: "Room 管理" }).click();
    await rooms.getByRole("button", { name: "恢复 Room" }).click();
    await expect(rooms.getByText("已归档", { exact: true })).toHaveCount(0);

    await runtime.control("stop", "subject");
    await expect(manager).toHaveCount(0);
    expect((await request.post(`${runtime.url}/api/subject/project/project-list`, { data: {} })).status())
      .toBe(404);
    await runtime.control("start", "subject");
    await expect(navigation.getByRole("button", { name: "甲项目", exact: true }))
      .toHaveAttribute("aria-pressed", "true");
    await expect(rooms.getByRole("heading", { name: "讨论室" })).toBeVisible();

    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    await page.goto(runtime.url);
    await page.setViewportSize({ width: 390, height: 570 });
    await navigation.getByRole("button", { name: "甲项目", exact: true }).click();
    await views.getByRole("button", { name: "项目设置" }).click();
    await expect(navigation).toBeInViewport({ ratio: 1 });
    await expect(views).toBeInViewport({ ratio: 1 });
    const profile = manager.locator(".project-profile");
    const connection = profile.getByRole("status");
    await expect(profile).toBeInViewport({ ratio: 1 });
    await expect(connection).toHaveText("已连接");
    await expect(page.locator("footer")).toHaveCount(0);
    await expect.poll(() => manager.boundingBox()).toEqual({ x: 0, y: 0, width: 390, height: 570 });
    const { fontSize, lineHeight } = await views.getByRole("button", { name: "项目设置" })
      .evaluate((element) => {
        const { fontSize, lineHeight } = getComputedStyle(element);
        return { fontSize, lineHeight };
      });
    const secondarySize = await detail.getByText("项目描述", { exact: true })
      .evaluate((element) => getComputedStyle(element).fontSize);
    const nameButton = profile.getByRole("button", { name: "用户", exact: true });
    await expect(nameButton).toHaveCSS("font-size", fontSize);
    await expect(nameButton).toHaveCSS("line-height", lineHeight);
    const connectionButton = profile.getByRole("button", { name: "连接详情" });
    await expect(connectionButton).toHaveCSS("font-size", secondarySize);
    await connectionButton.click();
    const connectionUrl = profile.getByText(new URL("/observer/events", runtime.url).href).last();
    await expect(connectionUrl).toBeVisible();
    await expect(connectionUrl).toHaveCSS("font-size", secondarySize);
    await expect(profile.getByRole("button", { name: "断开连接" })).toHaveCSS("font-size", fontSize);
    await profile.getByRole("button", { name: "断开连接" }).click();
    await expect(connection).toHaveText("已断开");
    await expect(detail.getByRole("textbox", { name: "项目描述" })).toHaveValue("保留项目描述");
    await profile.getByRole("button", { name: "连接", exact: true }).click();
    await expect(connection).toHaveText("已连接");
    await page.keyboard.press("Escape");
    await profile.locator(".instance-menu-trigger").click();
    const userSettings = profile.getByRole("menuitem", { name: "用户设置" });
    await expect(userSettings).toBeFocused();
    await expect(userSettings).toHaveCSS("font-size", fontSize);
    await expect(userSettings).toHaveCSS("line-height", lineHeight);
    await expect(profile.locator(".instance-menu-name")).toHaveCSS("font-size", fontSize);
    await expect(profile.locator(".instance-menu-status")).toHaveCSS("font-size", secondarySize);
    await test.step("菜单间距随字号缩放，窄屏状态保持单行", async () => {
      const menu = profile.locator(".instance-menu");
      const state = menu.locator(".instance-menu-state");
      const rowMetrics = () => userSettings.evaluate((element) => {
        const { paddingBlockStart, columnGap } = getComputedStyle(element);
        return {
          height: element.getBoundingClientRect().height,
          padding: parseFloat(paddingBlockStart),
          gap: parseFloat(columnGap),
        };
      });
      const original = await rowMetrics();
      await expect(state).toHaveText("已连接");
      await expect(state).toHaveCSS("white-space", "nowrap");
      expect(original.height).toBeGreaterThanOrEqual(32);
      expect(original.height).toBeLessThan(40);

      const scale = await page.addStyleTag({ content: `:root {
        --ghrah-ui-font-size-body: 1.125rem;
        --ghrah-ui-font-size-secondary: 1rem;
      }` });
      await expect(userSettings).toHaveCSS("font-size", "18px");
      const enlarged = await rowMetrics();
      expect(enlarged.height).toBeGreaterThan(original.height);
      expect(enlarged.padding).toBeGreaterThan(original.padding);
      expect(enlarged.gap).toBeGreaterThan(original.gap);
      await expect(menu).toBeInViewport({ ratio: 1 });
      const url = menu.locator(".instance-menu-status code");
      expect(await url.evaluate((element) => element.scrollWidth > element.clientWidth)).toBe(true);
      await scale.evaluate((element) => element.remove());
      await expect(userSettings).toHaveCSS("font-size", fontSize);

      const spacing = await page.addStyleTag({ content: `:root {
        --ghrah-ui-space-text-4: 0.75em;
        --ghrah-ui-space-text-5: 0.875em;
      }` });
      await expect(userSettings).toHaveCSS("font-size", fontSize);
      const spaced = await rowMetrics();
      expect(spaced.padding).toBeGreaterThan(original.padding);
      expect(spaced.gap).toBeGreaterThan(original.gap);
      await spacing.evaluate((element) => element.remove());
    });
    await page.keyboard.press("Enter");
    const displayName = profile.getByRole("textbox", { name: "用户显示名称" });
    await expect(displayName).toHaveCSS("font-size", fontSize);
    await expect(displayName).toHaveCSS("line-height", lineHeight);
    await displayName.fill("工作台");
    await displayName.press("Enter");
    await expect(profile.getByRole("button", { name: "工作台" })).toBeVisible();
    expect(await manager.evaluate((element) => element.scrollWidth)).toBe(390);
    await expect(detail.getByRole("textbox", { name: "项目描述" })).toHaveValue("保留项目描述");
    await views.getByRole("button", { name: "Room 管理" }).click();
    await expect(rooms.getByRole("heading", { name: "讨论室" })).toBeVisible();
    await views.getByRole("button", { name: "Workspace 管理" }).click();
    await expect(sharedRow.getByText("默认 Workspace", { exact: true })).toBeVisible();
    await sharedRow.getByRole("combobox", { name: "解除后的默认 Workspace" }).selectOption({ label: "开发目录" });
    await sharedRow.getByRole("button", { name: "解除关联" }).click();
    await expect(sharedRow).toHaveCount(0);
    await expect(workspaces.getByRole("listitem").filter({ hasText: "开发目录" })
      .getByText("默认 Workspace", { exact: true })).toBeVisible();
    expect(await readFile(note, "utf8")).toBe("保留目录内容");
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
