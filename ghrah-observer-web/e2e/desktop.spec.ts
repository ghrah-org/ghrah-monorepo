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
    const source = await readFile(manifest, "utf8");
    const withEditor = source.replace('desktop_tabs = ["subject"]', 'desktop_tabs = ["subject", "text-editor"]')
      .replace("[settings.observer]\n", [
        "[settings.observer]",
        'desktop_modules.text-editor = ' + JSON.stringify(join(root, "text-editor/dist")),
        'desktop_files = ["text-editor"]', 'desktop_borrow_hosts = ["text-editor"]',
        fixture === "chat" ? 'desktop_tabs = ["text-editor"]' : "", "",
      ].join("\n"));
    await writeFile(manifest, withEditor);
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
    await expect(settings.locator(".obs-tabs")).toHaveCount(0);
    await expect(settings.getByRole("button", { name: "新建窗口" })).toHaveCount(0);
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
    await expect(dock(page, "Text Editor")).toHaveCount(1);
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

test("编辑器按标签保管文件，保存检测外部修改，另存为后切换写入目标", async ({ page }) => {
  await withDesktop(page, "project", async () => {
    // 用浏览器的专用文件系统提供真实句柄，仅替代自动化无法点击的系统对话框。
    await page.evaluate(async () => {
      const root = await navigator.storage.getDirectory();
      const source = await root.getFileHandle("笔记.txt", { create: true });
      const writer = await source.createWritable();
      await writer.write("\uFEFF第一行\r\n第二行");
      await writer.close();
      Object.assign(window, {
        showOpenFilePicker: async () => [source],
        showSaveFilePicker: () => root.getFileHandle("副本.txt", { create: true }),
      });
    });
    const read = (name: string) => page.evaluate(async name => {
      const handle = await (await navigator.storage.getDirectory()).getFileHandle(name);
      return Array.from(new Uint8Array(await (await handle.getFile()).arrayBuffer()));
    }, name);
    await dock(page, "文本编辑器").click();
    const win = page.locator(".obs-window.front");
    const button = (name: string) => win.getByRole("button", { name, exact: true });
    const text = win.getByRole("textbox", { name: "本地文本" });
    await button("打开文件").click();
    await expect(text).toHaveValue("第一行\n第二行");
    await text.fill("修改\n第二行");
    await expect(button("• 笔记.txt")).toBeVisible();
    page.once("dialog", dialog => dialog.dismiss());
    await button("打开文件").click();
    await expect(text).toHaveValue("修改\n第二行");
    await button("新建标签").click();
    await expect(text).toHaveValue("");
    await text.fill("标签二");
    await button("• 笔记.txt").click();
    await button("拆为独立窗口").click();
    await expect(win.locator(".obs-tabs")).toHaveCount(0);
    await text.press("Control+s");
    await expect(win.getByRole("status")).toHaveText("已保存");
    await expect(read("笔记.txt")).resolves.toEqual([...Buffer.from("\uFEFF修改\r\n第二行")]);
    await page.evaluate(async () => {
      const file = await (await navigator.storage.getDirectory()).getFileHandle("笔记.txt");
      const stream = await file.createWritable();
      await stream.write("外部修改");
      await stream.close();
    });
    await text.fill("我的修改");
    await button("保存").click();
    await expect(win.getByRole("status")).toContainText("外部更改");
    await expect(text).toHaveValue("我的修改");
    await button("另存为").click();
    await expect(win.getByRole("status")).toHaveText("已保存");
    await text.fill("继续写");
    await button("保存").click();
    await expect(win.getByRole("status")).toHaveText("已保存");
    await expect(read("副本.txt")).resolves.toEqual([...Buffer.from("\uFEFF继续写")]);
    await expect(read("笔记.txt")).resolves.toEqual([...Buffer.from("外部修改")]);
  });
});

test("浏览器无文件句柄时可打开本地文件、拒绝二进制并下载副本", async ({ page }) => {
  await withDesktop(page, "project", async () => {
    await page.evaluate(() => {
      Object.assign(window, { showOpenFilePicker: undefined, showSaveFilePicker: undefined });
    });
    await dock(page, "文本编辑器").click();
    const win = page.locator(".obs-editor");
    const text = win.getByRole("textbox");
    const path = test.info().outputPath("文件.txt");
    await writeFile(path, "原始内容");
    const picker = page.waitForEvent("filechooser");
    await win.getByRole("button", { name: "打开文件" }).click();
    await (await picker).setFiles(path);
    await expect(text).toHaveValue("原始内容");
    await win.locator("input").setInputFiles({ name: "bad", mimeType: "application/octet-stream", buffer: Buffer.from([0xff]) });
    await expect(win.getByRole("status")).toContainText("UTF-8");
    await expect(text).toHaveValue("原始内容");
    await text.fill("下载的内容");
    const download = page.waitForEvent("download");
    await win.getByRole("button", { name: "下载副本" }).click();
    const result = await download;
    expect(result.suggestedFilename()).toBe("文件.txt");
    expect(await readFile(await result.path(), "utf8")).toBe("下载的内容");
    expect(await readFile(path, "utf8")).toBe("原始内容");
  });
});

test("同一实例拆出 Room 后合回，跨窗移动与关窗保管不重建输入框", async ({ page, request }) => {
  await withDesktop(page, "chat", async ({ url }) => {
    const api = url + "/api/subject/project/";
    const project = await request.post(api + "project-create", { data: { request_id: "p", name: "多窗项目" } });
    const { project_id } = await project.json();
    await expect(await request.post(api + "room-create", {
      data: { request_id: "r", name: "多窗房间", project_id },
    })).toBeOK();
    await dock(page, "Subject").click();
    const windows = page.locator('.obs-window[aria-label="Subject"]');
    const front = page.locator(".obs-window.front");
    const button = (name: string) => front.getByRole("button", { name, exact: true });
    const take = front.getByRole("combobox", { name: "移入标签" });
    const source = await front.getAttribute("data-window");
    await button("多窗项目").click();
    await front.locator(".room-list-row").filter({ hasText: "多窗房间" }).click();
    const editor = front.getByLabel("消息", { exact: true });
    await editor.fill("保留草稿");
    const original = await editor.elementHandle();
    const content = (await front.locator(".obs-view").getAttribute("data-content"))!;

    await button("拆为独立窗口").click();
    await expect(windows).toHaveCount(2);
    await expect(front).not.toHaveAttribute("data-window", source!);
    await expect(editor).toHaveValue("保留草稿");
    await editor.fill("独立窗续写");
    await button("最小化").click();
    await take.selectOption(content);
    await expect(windows).toHaveCount(1);
    await expect(editor).toHaveValue("独立窗续写");

    await button("新建窗口").click();
    await expect(windows).toHaveCount(2);
    await take.selectOption(content);
    await expect(editor).toHaveValue("独立窗续写");
    await button("关闭窗口").click();
    await expect(windows).toHaveCount(1);
    await expect(front).toHaveAttribute("data-window", source!);
    await expect(take).toContainText("已收起");
    await take.selectOption(content);
    await expect(editor).toHaveValue("独立窗续写");
    expect(await editor.evaluate((el, old) => el === old, original)).toBe(true);
    await expect(dock(page, "Subject")).toHaveCount(1);
  });
});

test("多标签按内容身份重排，托盘可切换同一应用的窗口，退出回收全部内容", async ({ page }) => {
  await withDesktop(page, "project", async () => {
    await dock(page, "Subject").click();
    const front = page.locator(".obs-window.front");
    const button = (name: string) => front.getByRole("button", { name, exact: true });
    const tabs = front.locator(".obs-tabs > div button");
    const first = await front.getAttribute("data-window");
    await button("新建标签").click();
    await expect(tabs).toHaveText(["标签 1", "标签 2"]);
    await expect(page.locator(".subject-project")).toHaveCount(2);
    await expect(button("标签 2")).toHaveAttribute("aria-pressed", "true");
    await button("标签左移").click();
    await expect(tabs).toHaveText(["标签 2", "标签 1"]);
    await button("标签 1").click();
    await button("拆为独立窗口").click();
    await expect(page.locator(".obs-window")).toHaveCount(2);
    const tray = page.getByRole("button", { name: "应用程序托盘" });
    await tray.click();
    await page.getByRole("combobox", { name: "Subject · 窗口" }).selectOption(first!);
    await expect(front).toHaveAttribute("data-window", first!);
    await expect(tabs).toHaveText(["标签 2"]);
    await page.screenshot({ path: test.info().outputPath("multi.png") });
    await tray.click();
    page.once("dialog", dialog => dialog.accept());
    await page.getByRole("button", { name: "退出 Subject" }).click();
    await expect(page.locator(".obs-window, .obs-view, .subject-project")).toHaveCount(0);
  });
});

test("两个内容打开同一 Room，草稿独立且拆窗后分别保留", async ({ page, request }) => {
  await withDesktop(page, "chat", async ({ url }) => {
    const api = url + "/api/subject/project/";
    const project = await request.post(api + "project-create", { data: { request_id: "p", name: "草稿项目" } });
    const { project_id } = await project.json();
    await expect(await request.post(api + "room-create", {
      data: { request_id: "r", name: "草稿房间", project_id },
    })).toBeOK();
    await dock(page, "Subject").click();
    const front = page.locator(".obs-window.front");
    const button = (name: string) => front.getByRole("button", { name, exact: true });
    const view = front.locator(".obs-view:visible");
    const editor = view.getByLabel("消息", { exact: true });
    await button("草稿项目").click();
    await view.locator(".room-list-row").filter({ hasText: "草稿房间" }).click();
    await editor.fill("甲的草稿");
    const attachments = view.locator(".room-draft-attachment");
    const uploaded = page.waitForResponse(r => r.url().includes("/attachment-upload?"));
    await view.locator('.project-chat-host input[type="file"]').setInputFiles({
      name: "甲.txt", mimeType: "text/plain", buffer: Buffer.from("one"),
    });
    expect((await uploaded).ok()).toBe(true);
    await expect(attachments).toHaveCount(1);
    await button("新建标签").click();
    await expect(button("标签 2")).toHaveAttribute("aria-pressed", "true");
    await view.getByRole("button", { name: "草稿项目", exact: true }).click();
    await view.locator(".room-list-row").filter({ hasText: "草稿房间" }).click();
    await expect(editor).toHaveValue("");
    await expect(attachments).toHaveCount(0);
    await editor.fill("乙的草稿");
    await button("拆为独立窗口").click();
    await expect(page.locator(".obs-window")).toHaveCount(2);
    await expect(editor).toHaveValue("乙的草稿");
    await button("最小化").click();
    await expect(editor).toHaveValue("甲的草稿");
    await expect(attachments).toHaveCount(1);
  });
});

test("编辑器借还真实 Room，关来源窗后继续输入并按原内容恢复", async ({ page, request }) => {
  await withDesktop(page, "chat", async ({ url }) => {
    const api = url + "/api/subject/project/";
    const project = await request.post(api + "project-create", { data: { request_id: "p", name: "协作项目" } });
    const { project_id } = await project.json();
    const room = await request.post(api + "room-create", {
      data: { request_id: "r", name: "开发讨论", project_id },
    });
    const { room_id } = await room.json();
    const template = await request.post(url + "/api/subject/agent-templates/create", {
      data: { request_id: "t", config: { metadata: { namespace: "test", name: "writer" } } },
    });
    const agent = await request.post(api + "project-agent-create", {
      data: { request_id: "a", project_id, name: "助手", template_id: (await template.json()).template_id,
        template_revision: 1, abilities: [] },
    });
    const { agent_id } = await agent.json();
    await expect(await request.post(api + "room-member-add", {
      data: { project_id, room_id, agent_id, expected_revision: 0 },
    })).toBeOK();
    await dock(page, "Subject").click();
    const source = page.locator('.obs-window[aria-label="Subject"]');
    const editor = page.locator('.obs-window[aria-label="文本编辑器"]');
    await source.getByRole("button", { name: "协作项目", exact: true }).click();
    await source.locator(".room-list-row").filter({ hasText: "开发讨论" }).click();
    const input = page.getByLabel("消息", { exact: true });
    await input.fill("原稿");
    const recipient = page.getByRole("combobox", { name: "收件 Agent" });
    await recipient.selectOption(agent_id);
    const original = await input.elementHandle();
    const tab = (await source.locator(".obs-view").getAttribute("data-content"))!;
    const gate = Promise.withResolvers<void>();
    const started = Promise.withResolvers<void>();
    await page.route("**/attachment-upload?*", async route => {
      started.resolve();
      await gate.promise;
      await route.continue();
    }, { times: 1 });
    const upload = page.waitForResponse(r => r.url().includes("/attachment-upload?"));
    await source.locator('.project-chat-host input[type="file"]').setInputFiles({
      name: "演示.txt", mimeType: "text/plain", buffer: Buffer.from("demo"),
    });
    await started.promise;
    await dock(page, "文本编辑器").click();
    const borrow = editor.getByRole("combobox", { name: "借入标签" });
    await expect(borrow).toContainText("开发讨论");
    await borrow.selectOption(tab);
    const guest = editor.getByRole("complementary", { name: "借入内容" });
    await expect(guest.getByLabel("消息", { exact: true })).toHaveValue("原稿");
    await expect(guest.locator(".project-navigation")).toBeHidden();
    await expect(recipient).toHaveValue(agent_id);
    gate.resolve();
    expect((await upload).ok()).toBe(true);
    await expect(guest.locator(".room-draft-attachment")).toHaveCount(1);
    const text = editor.getByRole("textbox", { name: "本地文本" });
    await text.fill("前缀示例代码\n第二行后缀");
    await text.evaluate((el: HTMLTextAreaElement) => el.setSelectionRange(2, 10));
    await editor.getByRole("button", { name: "引用选区到草稿" }).click();
    await expect(input).toHaveValue("原稿\n\n> 示例代码\n> 第二行");
    await page.screenshot({ path: test.info().outputPath("paired.png") });
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(input).toBeInViewport();
    await expect(text).toBeInViewport();
    expect((await guest.boundingBox())!.y).toBeGreaterThan((await text.boundingBox())!.y);
    await page.screenshot({ path: test.info().outputPath("paired-narrow.png") });
    await page.setViewportSize({ width: 1280, height: 720 });
    await editor.getByRole("button", { name: "归还标签" }).click();
    await expect(source.getByLabel("消息", { exact: true })).toBeVisible();
    await borrow.selectOption(tab);
    await expect(guest).toBeVisible();
    await dock(page, "Subject").click();
    await source.getByRole("button", { name: "关闭窗口" }).click();
    await input.fill("关窗后续写");
    await editor.getByRole("button", { name: "关闭窗口" }).click();
    await expect(input).toBeHidden();
    await dock(page, "Subject").click();
    await expect(input).toHaveValue("关窗后续写");
    await expect(recipient).toHaveValue(agent_id);
    expect(await input.evaluate((el, old) => el === old, original)).toBe(true);
    await expect(source.locator(".room-draft-attachment")).toHaveCount(1);
    await dock(page, "文本编辑器").click();
    await expect(text).toHaveValue("前缀示例代码\n第二行后缀");
    await borrow.selectOption(tab);
    await expect(guest).toBeVisible();
    const tray = page.getByRole("button", { name: "应用程序托盘" });
    await tray.click();
    page.once("dialog", dialog => dialog.accept());
    await page.getByRole("button", { name: "退出 文本编辑器" }).click();
    await expect(editor).toHaveCount(0);
    await expect(source.getByLabel("消息", { exact: true })).toHaveValue("关窗后续写");
    await dock(page, "文本编辑器").click();
    await expect(text).toHaveValue("");
    await text.fill("保留编辑器");
    await borrow.selectOption(tab);
    await expect(guest).toBeVisible();
    await tray.click();
    page.once("dialog", dialog => dialog.accept());
    await page.getByRole("button", { name: "退出 Subject" }).click();
    await expect(guest).toHaveCount(0);
    await expect(input).toHaveCount(0);
    await expect(text).toHaveValue("保留编辑器");
  });
});

test("来源服务撤回会移除借入项，重新发布不会接管旧绑定", async ({ page, request }) => {
  await withDesktop(page, "chat", async ({ url, control }) => {
    const api = url + "/api/subject/project/";
    const project = await request.post(api + "project-create", { data: { request_id: "p", name: "重启项目" } });
    const { project_id } = await project.json();
    await expect(await request.post(api + "room-create", {
      data: { request_id: "r", name: "撤回测试", project_id },
    })).toBeOK();
    await dock(page, "Subject").click();
    await page.getByRole("button", { name: "重启项目", exact: true }).click();
    await page.locator(".room-list-row").filter({ hasText: "撤回测试" }).click();
    await page.getByLabel("消息", { exact: true }).fill("不会交给下一次发布");
    await dock(page, "文本编辑器").click();
    const text = page.getByRole("textbox", { name: "本地文本" });
    await text.fill("编辑器独立存活");
    const borrow = page.getByRole("combobox", { name: "借入标签" });
    await borrow.selectOption({ label: "撤回测试 · 标签 1" });
    const guest = page.getByRole("complementary", { name: "借入内容" });
    await expect(guest).toBeVisible();
    const dependents = [
      "subject-agent-templates", "subject-settings", "subject-instance-settings",
      "subject-navigation", "subject-agent-manager",
    ];
    for (const service of dependents) await control("stop", service);
    await expect(guest.getByLabel("消息", { exact: true })).toHaveValue("不会交给下一次发布");
    await control("stop", "subject");
    await expect(dock(page, "Subject")).toHaveCount(0);
    await expect(guest).toHaveCount(0);
    await expect(borrow).toHaveCount(0);
    await control("start", "subject");
    for (const service of dependents.toReversed()) await control("start", service);
    await expect(dock(page, "Subject")).toBeEnabled();
    await expect(guest).toHaveCount(0);
    await expect(borrow).toBeDisabled();
    await expect(text).toHaveValue("编辑器独立存活");
  });
});

test("协议错误中断待确认操作，确认重开不会重放命令", async ({ page }) => {
  await page.addInitScript(() => {
    const send = WebSocket.prototype.send;
    WebSocket.prototype.send = function (data) {
      if (!this.url.endsWith("/observer/desktop/v1")) return send.call(this, data);
      const count = Number(sessionStorage.getItem("commands")) + 1;
      sessionStorage.setItem("commands", String(count));
      send.call(this, count === 1 ? "{}" : data);
    };
  });
  await withDesktop(page, "project", async () => {
    await dock(page, "Subject").click();
    const notice = page.locator(".obs-notice");
    await expect(notice).toContainText("协议");
    await expect(notice).toContainText("结果未确认");
    page.once("dialog", dialog => dialog.accept());
    await notice.getByRole("button", { name: "新建桌面" }).click();
    await expect(dock(page, "Subject")).toBeEnabled();
    expect(await page.evaluate(() => sessionStorage.getItem("commands"))).toBe("1");
    await dock(page, "Subject").click();
    await expect(page.locator(".subject-project")).toBeVisible();
  });
});
