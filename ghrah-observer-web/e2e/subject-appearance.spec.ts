import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { start, writeAgentconfManifest } from "./observer-runtime.ts";

const api = "/api/subject/appearance";

async function openAppearance(page: Page) {
  await page.locator(".project-profile .instance-menu-trigger").click();
  await page.getByRole("menuitem", { name: "系统设置" }).click();
  const dialog = page.getByRole("dialog", { name: "实例设置" });
  await dialog.getByRole("button", { name: "外观", exact: true }).click();
  return {
    dialog,
    form: dialog.getByRole("form", { name: "外观设置" }),
    mode: dialog.getByLabel("明暗模式"),
    scale: dialog.getByLabel("文字大小"),
    file: dialog.getByLabel("选择主背景图"),
    transparency: dialog.getByRole("slider", { name: "背景图透明度" }),
  };
}

async function backgroundFile(page: Page, mimeType: "image/png" | "image/jpeg" | "image/webp", name: string) {
  const data = await page.evaluate((mime) => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 256;
    const context = canvas.getContext("2d")!;
    const frame = context.createImageData(256, 256);
    let seed = 42;
    for (let i = 0; i < frame.data.length; i += 4) {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      frame.data[i] = seed >>> 24;
      frame.data[i + 1] = (seed >>> 16) & 255;
      frame.data[i + 2] = (seed >>> 8) & 255;
      frame.data[i + 3] = 255;
    }
    context.putImageData(frame, 0, 0);
    return canvas.toDataURL(mime, 0.9).split(",")[1]!;
  }, mimeType);
  return { name, mimeType, buffer: Buffer.from(data, "base64") };
}

test("Subject 预览明暗、文字大小和背景图，保存后切换项目、刷新和重启均可恢复", async ({ page, request }) => {
  test.setTimeout(60_000);
  page.setDefaultTimeout(8000);
  const directory = await mkdtemp(join(tmpdir(), "ghrah-appearance-"));
  const socket = join(directory, "control.sock");
  let runtime: Awaited<ReturnType<typeof start>> | undefined;
  try {
    const manifest = await writeAgentconfManifest(directory, join(directory, "agentconf.db"));
    runtime = await start(manifest, socket);
    const post = async (action: string, data: object) => {
      const response = await request.post(`${runtime!.url}/api/subject/project/${action}`, { data });
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    };
    const first = await post("project-create", { name: "外观项目甲", request_id: "first" });
    await post("project-create", { name: "外观项目乙", request_id: "second" });
    await post("room-create", { name: "外观测试 Room", request_id: "room", project_id: first.project_id });
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto(runtime.url);
    const project = page.locator(".subject-project");
    const workspace = project.locator(".project-workspace");
    const canvasImage = workspace.locator(".project-workspace-background");
    const profileName = project.locator(".instance-display-name");
    const room = project.locator(".project-room");
    const roomTitle = room.locator(".project-room-header h2");
    const editor = page.getByLabel("消息", { exact: true });
    await page.getByRole("button", { name: "外观项目甲", exact: true }).click();
    await page.locator(".room-list-row").filter({ hasText: "外观测试 Room" }).click();
    await expect(roomTitle).toHaveText("外观测试 Room");
    await editor.fill("外观变化时保留的 Room 草稿");
    await expect(workspace).toHaveCSS("background-color", "rgb(252, 250, 244)");
    await page.emulateMedia({ colorScheme: "dark" });
    await expect(workspace).toHaveCSS("background-color", "rgb(16, 19, 18)");

    const appearance = await openAppearance(page);
    await expect(appearance.mode).toHaveValue("system");
    await appearance.mode.selectOption("light");
    await expect(workspace).toHaveCSS("background-color", "rgb(252, 250, 244)");
    await expect(appearance.dialog).toHaveCSS("background-color", "rgb(252, 250, 244)");
    await expect(room).toHaveCSS("color-scheme", "light");
    await appearance.scale.focus();
    await appearance.scale.selectOption("125");
    await expect(profileName).toHaveCSS("font-size", "17.5px");
    await expect(roomTitle).toHaveCSS("font-size", "20px");
    await expect(appearance.dialog.locator("h1")).toHaveCSS("font-size", "25px");
    await expect(page.locator("html")).toHaveCSS("font-size", "16px");

    await appearance.dialog.getByRole("button", { name: "Ability 配置" }).click();
    const confirmation = page.getByRole("alertdialog", { name: "未保存的更改" });
    await expect(confirmation).toBeVisible();
    await confirmation.getByRole("button", { name: "继续编辑" }).click();
    await expect(appearance.scale).toBeFocused();
    await appearance.form.getByRole("button", { name: "取消更改" }).click();
    await expect(appearance.scale).toHaveValue("100");
    await expect(workspace).toHaveCSS("background-color", "rgb(16, 19, 18)");

    await page.emulateMedia({ colorScheme: "light" });
    await page.setViewportSize({ width: 390, height: 844 });
    await appearance.mode.selectOption("dark");
    await appearance.scale.selectOption("125");
    await expect(appearance.dialog).toHaveCSS("background-color", "rgb(16, 19, 18)");
    const content = appearance.dialog.locator(".instance-settings-content");
    await expect.poll(() => content.evaluate((element) => element.scrollWidth - element.clientWidth)).toBe(0);

    const png = await backgroundFile(page, "image/png", "工作区.png");
    expect(png.buffer.length).toBeGreaterThan(32 * 1024);
    await appearance.file.setInputFiles(png);
    await expect(appearance.form.getByRole("img", { name: "主背景图预览" })).toBeVisible();
    await expect(canvasImage).toHaveCSS("opacity", "0.35");
    await appearance.transparency.focus();
    await appearance.transparency.press("Home");
    await expect(canvasImage).toHaveCSS("opacity", "1");
    await appearance.transparency.press("End");
    await expect(canvasImage).toHaveCSS("opacity", "0");
    await expect(workspace).toHaveCSS("opacity", "1");
    await appearance.transparency.fill("40");
    await appearance.form.getByRole("button", { name: "保存外观" }).click();
    await expect(appearance.form.getByText("外观已保存。")).toBeVisible();
    await expect(canvasImage).toHaveCSS("opacity", "0.6");

    await appearance.dialog.getByRole("button", { name: "Ability 配置" }).click();
    const ability = appearance.dialog.getByRole("region", { name: "能力管理", exact: true });
    await expect(ability).toHaveCSS("font-size", "17.5px");
    await expect(ability).toHaveCSS("color-scheme", "dark");
    await appearance.dialog.getByRole("button", { name: "模型与 MCP", exact: true }).click();
    await expect(appearance.dialog.locator(".connections")).toHaveCSS("color-scheme", "dark");
    await appearance.dialog.getByRole("button", { name: "关闭实例设置" }).click();
    await expect(project.locator(".instance-menu-trigger")).toBeFocused();
    await expect(editor).toHaveValue("外观变化时保留的 Room 草稿");
    await page.getByRole("button", { name: "外观项目乙", exact: true }).click();
    await expect(canvasImage).toHaveCSS("opacity", "0.6");
    await page.reload();
    await expect(canvasImage).toHaveJSProperty("naturalWidth", 256);

    const previousUrl = runtime.url;
    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    expect(runtime.url).not.toBe(previousUrl);
    await page.goto(runtime.url);
    await expect(canvasImage).toHaveJSProperty("naturalWidth", 256);
    await expect(canvasImage).toHaveCSS("opacity", "0.6");
    await expect(profileName).toHaveCSS("font-size", "17.5px");
    await expect(workspace).toHaveCSS("background-color", "rgb(16, 19, 18)");
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});

test("无效图片、上传失败和修订冲突保留最后一次保存，确认后可替换或移除", async ({ page, context, request }) => {
  test.setTimeout(60_000);
  page.setDefaultTimeout(8000);
  const directory = await mkdtemp(join(tmpdir(), "ghrah-appearance-conflict-"));
  let runtime: Awaited<ReturnType<typeof start>> | undefined;
  try {
    const manifest = await writeAgentconfManifest(directory, join(directory, "agentconf.db"));
    runtime = await start(manifest, join(directory, "control.sock"));
    const saved = async () => (await request.get(runtime!.url + api)).json();
    await page.goto(runtime.url);
    const first = await openAppearance(page);
    const firstFile = await backgroundFile(page, "image/jpeg", "早先.jpg");
    await first.file.setInputFiles(firstFile);
    await first.form.getByRole("button", { name: "保存外观" }).click();
    await expect(first.form.getByText("外观已保存。")).toBeVisible();
    const original = await saved();
    expect(original.image.mime).toBe("image/jpeg");

    const other = await context.newPage();
    other.setDefaultTimeout(8000);
    await other.goto(runtime.url);
    const second = await openAppearance(other);
    const bad = { name: "坏图片.png", mimeType: "image/png", buffer: Buffer.from("\x89PNG\r\n\x1a\n", "latin1") };
    await second.file.setInputFiles(bad);
    await expect(second.form.getByRole("alert")).toHaveText("无法解码背景图。");
    expect((await saved()).revision).toBe(original.revision);

    const replacement = await backgroundFile(other, "image/webp", "替换.webp");
    await second.file.setInputFiles(replacement);
    await expect(second.form.getByText("替换.webp", { exact: true })).toBeVisible();
    const previewUrl = await second.form.getByRole("img", { name: "主背景图预览" }).getAttribute("src");
    await other.route(`**${api}/upload`, (route) => route.abort(), { times: 1 });
    await second.form.getByRole("button", { name: "保存外观" }).click();
    await expect(second.form.getByRole("alert")).toHaveText("无法保存外观，请重试。");
    expect((await saved()).image.image_id).toBe(original.image.image_id);

    await first.mode.selectOption("dark");
    await first.form.getByRole("button", { name: "保存外观" }).click();
    await expect(first.form.getByText("外观已保存。")).toBeVisible();
    await second.form.getByRole("button", { name: "保存外观" }).click();
    await expect(second.form.getByRole("alert")).toContainText("外观已在另一处保存");
    expect((await saved()).image.image_id).toBe(original.image.image_id);
    await second.form.getByRole("button", { name: "保存外观" }).click();
    await expect(second.form.getByText("外观已保存。")).toBeVisible();
    expect((await saved()).image.mime).toBe("image/webp");
    expect(await other.evaluate(async (url) => (await fetch(url!).catch(() => null))?.ok ?? false, previewUrl)).toBe(false);
    const old = await request.post(`${runtime.url}${api}/image`, { data: { image_id: original.image.image_id, offset: 0 } });
    expect(old.status()).toBe(404);

    await page.route(`**${api}/image`, (route) => route.fulfill({ status: 404, json: { error: "NOT_FOUND" } }));
    await page.reload();
    const missing = await openAppearance(page);
    await expect(missing.form.getByText("无法读取已保存的背景图，已显示画布底色。")).toBeVisible();
    await expect(page.locator(".project-workspace-background")).toHaveCount(0);
    expect((await saved()).image.mime).toBe("image/webp");

    await second.form.getByRole("button", { name: "移除背景图" }).click();
    await second.dialog.getByRole("button", { name: "关闭实例设置" }).click();
    await other.getByRole("alertdialog").getByRole("button", { name: "放弃更改" }).click();
    await expect(other.locator(".project-workspace-background")).toHaveJSProperty("naturalWidth", 256);
    const reopened = await openAppearance(other);
    await reopened.form.getByRole("button", { name: "移除背景图" }).click();
    await reopened.form.getByRole("button", { name: "保存外观" }).click();
    await expect(reopened.form.getByText("外观已保存。")).toBeVisible();
    await expect(other.locator(".project-workspace-background")).toHaveCount(0);
    expect((await saved()).image).toBeNull();
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
