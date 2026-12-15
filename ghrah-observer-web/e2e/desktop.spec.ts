import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { root, start, writeAgentconfManifest } from "./observer-runtime.ts";

async function withDesktop(page: Page, fixture: "chat" | "project", run: (runtime: Awaited<ReturnType<typeof start>>) => Promise<void>) {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-desktop-"));
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  try {
    const manifest = fixture === "chat" ? await writeAgentconfManifest(directory, join(directory, "agentconf.db"))
      : join(directory, "test.toml");
    if (fixture === "project") {
      const sample = await readFile(join(root, "examples/subject-project.toml"), "utf8");
      await writeFile(manifest, sample.replaceAll("../ghrah-", root + "ghrah-")
        .replace('".ghrah-data/subject-project"', JSON.stringify(join(directory, "subject"))));
    }
    const runtime = await start(manifest, join(directory, "control.sock"));
    try {
      await page.goto(runtime.url + "/desktop");
      await expect(dock(page, "Subject")).toBeEnabled();
      await run(runtime);
      expect(errors).toEqual([]);
    } finally {
      await runtime.stop();
    }
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

function dock(page: Page, name: string) {
  return page.getByRole("navigation", { name: "Dock" }).getByRole("button", { name, exact: true });
}

test("双宿主独立，关窗保留 Project Room 草稿，确认退出只释放本桌面的视图", async ({ page, context, request }) => {
  await withDesktop(page, "chat", async ({ url }) => {
    const api = url + "/api/subject/project/";
    const project = await request.post(api + "project-create", { data: { request_id: "p", name: "桌面项目" } });
    const { project_id } = await project.json();
    await expect(await request.post(api + "room-create", {
      data: { request_id: "r", name: "桌面房间", project_id },
    })).toBeOK();
    const other = await context.newPage();
    await other.goto(url + "/desktop");
    await dock(other, "Subject").click();
    await expect(other.locator(".subject-project")).toBeVisible();
    await dock(page, "程序启动器").click();
    await page.screenshot({ path: test.info().outputPath("launcher.png") });
    const search = page.getByRole("textbox", { name: "搜索应用" });
    await expect(search).toBeFocused();
    await page.getByRole("button", { name: "从 Dock 取消固定 Subject" }).click();
    await expect(dock(page, "Subject")).toHaveCount(0);
    await search.focus();
    await search.fill("project");
    await search.press("Enter");
    await page.getByRole("button", { name: "桌面项目", exact: true }).click();
    await page.locator(".room-list-row").filter({ hasText: "桌面房间" }).click();
    const editor = page.getByLabel("消息", { exact: true });
    await editor.fill("关窗后继续写");
    const win = page.locator('.obs-window[aria-label="Subject"]');
    const first = await win.getAttribute("data-window");
    await win.getByRole("button", { name: "最小化", exact: true }).click();
    await expect(editor).toBeHidden();
    await dock(page, "Subject").click();
    await expect(win).toHaveAttribute("data-window", first!);
    await win.getByRole("button", { name: "关闭窗口", exact: true }).click();
    await expect(editor).toBeHidden();
    const tray = page.getByRole("button", { name: "应用程序托盘" });
    await tray.click();
    await page.screenshot({ path: test.info().outputPath("tray.png") });
    await page.getByText("后台运行").click();
    await expect(editor).toHaveValue("关窗后继续写");
    await expect(win).not.toHaveAttribute("data-window", first!);
    await tray.click();
    const exit = page.getByRole("button", { name: "退出 Subject" });
    page.once("dialog", dialog => dialog.dismiss());
    await exit.click();
    await expect(editor).toHaveValue("关窗后继续写");
    page.once("dialog", dialog => dialog.accept());
    await exit.click();
    await expect(win).toHaveCount(0);
    await expect(dock(page, "Subject")).toHaveCount(0);
    await expect(other.locator(".subject-project")).toBeVisible();
    await expect(await request.post(api + "project-list", { data: {} })).toBeOK();
    await other.close();
  });
});

test("模块失败可重试，窗口可拖动和缩放，撤回后不得自动重开", async ({ page }) => {
  await withDesktop(page, "project", async ({ control }) => {
    await page.route("**/components/subject/project-*.js", route => route.abort(), { times: 1 });
    await dock(page, "Subject").click();
    await expect(page.getByText(/无法加载 project.management/)).toBeVisible();
    await dock(page, "桌面设置").click();
    const settings = page.locator('.obs-window[aria-label="桌面设置"]');
    await expect(settings).toBeVisible();
    await settings.getByText("月夜").click();
    await settings.getByText("紧凑 Dock").click();
    const before = (await settings.boundingBox())!;
    const title = settings.locator(".obs-title");
    await title.hover();
    await page.mouse.down();
    await page.mouse.move(300, 160);
    await page.mouse.up();
    expect((await settings.boundingBox())!.x).toBeLessThan(before.x);
    const grip = settings.locator(".obs-grip");
    await grip.hover();
    await page.mouse.down();
    await page.mouse.move(640, 630);
    await page.mouse.up();
    expect((await settings.boundingBox())!.width).toBeGreaterThan(before.width);
    await settings.getByRole("button", { name: "最大化" }).click();
    await expect(settings).toHaveClass(/maximized/);
    await settings.getByRole("button", { name: "还原" }).click();
    await dock(page, "Subject").click();
    await page.getByRole("button", { name: "重试", exact: true }).click();
    await expect(page.locator(".subject-project")).toBeVisible();
    await dock(page, "桌面设置").click();
    await expect(settings).toHaveClass(/front/);
    await page.screenshot({ path: test.info().outputPath("windows.png") });
    await control("stop", "subject");
    await expect(dock(page, "Subject")).toHaveCount(0);
    await expect(settings).toBeVisible();
    await control("start", "subject");
    await expect(dock(page, "Subject")).toBeEnabled();
    await expect(page.locator(".subject-project")).toHaveCount(0);
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(settings).toHaveCSS("width", "390px");
    await page.getByRole("button", { name: "应用程序托盘" }).click();
    await expect(page.getByText("窗口已打开")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByText("窗口已打开")).toBeHidden();
  });
});

test("断线后保留当前视图，取消重连不丢失窗口，确认后新建空桌面", async ({ page }) => {
  await withDesktop(page, "project", async () => {
    await dock(page, "Subject").click();
    const project = page.locator(".subject-project");
    await project.getByRole("button", { name: "连接详情" }).click();
    await project.getByRole("button", { name: "断开连接" }).click();
    const reconnect = page.getByRole("button", { name: "新建桌面" });
    await expect(reconnect).toBeVisible();
    await expect(dock(page, "桌面设置")).toBeDisabled();
    await expect(page.getByRole("button", { name: "关闭窗口" })).toBeDisabled();
    page.once("dialog", dialog => dialog.dismiss());
    await reconnect.click();
    await expect(project).toBeVisible();
    page.once("dialog", dialog => dialog.accept());
    await reconnect.click();
    await expect(project).toHaveCount(0);
    await expect(dock(page, "Subject")).toBeEnabled();
    await expect(reconnect).toHaveCount(0);
  });
});

test("英文桌面支持键盘启动、关闭窗口与托盘恢复", async ({ page }) => {
  await withDesktop(page, "project", async ({ url }) => {
    await page.goto(url + "/desktop?lang=en");
    await dock(page, "Launcher").click();
    const search = page.getByRole("textbox", { name: "Search apps" });
    await search.fill("desktop settings");
    await search.press("Enter");
    await page.getByRole("button", { name: "Close window", exact: true }).click();
    await page.getByRole("button", { name: "Application tray" }).click();
    await page.getByText("In background").click();
    await expect(page.getByText("Wallpaper", { exact: true })).toBeVisible();
  });
});
