import { expect, test as base, type Locator } from "@playwright/test";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { withWindowsEdge } from "./windows-edge.ts";
import { root, start, writeAgentconfManifest } from "./observer-runtime.ts";

async function sample(canvas: Locator) {
  return canvas.evaluate((node: HTMLCanvasElement) => {
    const ctx = node.getContext("2d")!;
    const pixels = ctx.getImageData(0, 0, node.width, node.height).data;
    let hash = 0;
    for (let i = 0; i < pixels.length; i += 4 * 97) hash = (hash * 31 + pixels[i]!) | 0;
    return hash;
  });
}

async function arrange(win: Locator, left: number) {
  const page = win.page();
  const size = (await win.boundingBox())!;
  const grip = win.locator(".obs-grip");
  await grip.hover();
  await page.mouse.down();
  await page.mouse.move(size.x + 710, size.y + 506, { steps: 4 });
  await page.mouse.up();
  const current = (await win.boundingBox())!;
  await page.mouse.move(current.x + 100, current.y + 15);
  await page.mouse.down();
  await page.mouse.move(left + 100, 188, { steps: 4 });
  await page.mouse.up();
  await expect.poll(async () => Math.round((await win.boundingBox())!.x)).toBe(left);
}

const host = process.env.OBSERVER_TEST_WINDOWS_SSH;
const xvfb = process.env.OBSERVER_TEST_XVFB;
const test = base.extend<{ runtime: Awaited<ReturnType<typeof start>> }>({
  runtime: async ({}, use) => {
    if (!xvfb) throw new Error("需要为 Linux 宿主指定 OBSERVER_TEST_XVFB");
    const directory = await mkdtemp(join(tmpdir(), "ghrah-blender-"));
    try {
      const manifest = await writeAgentconfManifest(directory, join(directory, "agentconf.db"));
      const bridge = join(root, "ghrah-observer-backend/build/observer-x11");
      const config = "desktop_blender = { bridge = " + JSON.stringify(bridge) + ", xvfb = " + JSON.stringify(xvfb) + " }"
        + '\ndesktop_borrow_programs = ["Blender"]';
      const source = await readFile(manifest, "utf8");
      await writeFile(manifest, source.replace("[settings.observer]", "[settings.observer]\n" + config));
      const runtime = await start(manifest, join(directory, "control.sock"));
      try {
        await use(runtime);
      } finally {
        await runtime.stop();
      }
    } finally {
      await rm(directory, { recursive: true, force: true });
    }
  },
});

test.setTimeout(120000);
test.skip(!xvfb && !host, "仅显式指定私有 Xvfb 的主机运行");
if (host) {
  test.use({ page: async ({ runtime }, use) => withWindowsEdge(host, runtime.url, use) });
}

test("Linux 私有 Blender 逐窗呈现、输入与独立撤回", async ({ runtime, page }) => {
  const errors: string[] = [];
  const streams: { frames: number; inputs: number }[] = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("websocket", socket => {
    if (new URL(socket.url()).pathname !== "/observer/display/v1") return;
    const stream = { frames: 0, inputs: 0 };
    streams.push(stream);
    socket.on("framereceived", ({ payload }) => {
      if (Buffer.isBuffer(payload)) stream.frames++;
    });
    socket.on("framesent", ({ payload }) => {
      if (typeof payload === "string" && /^\[\d+,"(key|button)"/.test(payload)) stream.inputs++;
    });
  });
  try {
    await page.setViewportSize({ width: 1600, height: 900 });
    await page.goto(runtime.url + "/desktop");
    const dock = page.getByRole("navigation", { name: "Dock" });
    const blender = dock.getByRole("button", { name: "Blender" });
    await blender.click({ timeout: 5000 });
    const windows = page.locator(".obs-window:has(.obs-display)");
    const scene = windows.first();
    const canvas = scene.locator("canvas");
    await expect(canvas).toBeVisible({ timeout: 40000 });
    const id = await scene.getAttribute("data-window");
    await expect(canvas).toHaveJSProperty("width", 1280);
    await expect(canvas).toHaveJSProperty("height", 800);
    await arrange(scene, 112);
    await canvas.click();
    await canvas.press("F12");
    const render = windows.nth(1);
    const output = render.locator("canvas");
    await expect(output).toBeVisible({ timeout: 20000 });
    await expect(render).toHaveAccessibleName(/Render|Image Editor/);
    const firstResult = await render.getAttribute("data-window");
    await expect(render).not.toHaveAttribute("data-window", id!);
    await expect(output).toHaveJSProperty("width", 1280);
    await arrange(render, 850);
    await output.click();
    await output.press("Home");
    await expect.poll(() => sample(output)).not.toBe(await sample(canvas));
    const fit = await sample(output);
    await page.mouse.wheel(0, -100);
    await expect.poll(() => sample(output)).not.toBe(fit);
    await output.press("Home");
    await expect(render).toHaveAccessibleName(/Image Editor|Render/);
    expect(streams.filter(stream => stream.frames && stream.inputs).length).toBeGreaterThanOrEqual(2);
    await page.screenshot({ path: test.info().outputPath("two-windows.png") });
    const api = runtime.url + "/api/subject/project/";
    const project = await page.request.post(api + "project-create", { data: { request_id: "p", name: "建模项目" } });
    const { project_id } = await project.json();
    await expect(await page.request.post(api + "room-create", {
      data: { request_id: "r", name: "渲染讨论", project_id },
    })).toBeOK();
    const subject = dock.getByRole("button", { name: "Subject" });
    await subject.click();
    await page.getByRole("button", { name: "建模项目", exact: true }).click();
    await page.locator(".room-list-row").filter({ hasText: "渲染讨论" }).click();
    const draft = page.getByLabel("消息", { exact: true });
    await draft.fill("请检查立方体的光照");
    await subject.click();
    await expect(draft).toBeHidden();
    const borrow = render.getByRole("combobox", { name: "借入标签" });
    await borrow.selectOption({ label: "渲染讨论 · 标签 1" });
    const guest = render.getByRole("complementary", { name: "借入内容" });
    await expect(guest.getByLabel("消息", { exact: true })).toHaveValue("请检查立方体的光照");
    await expect(output).toBeInViewport();
    await draft.fill("在渲染窗口续写");
    await render.getByRole("button", { name: "关闭窗口" }).click();
    await expect(windows).toHaveCount(1, { timeout: 15000 });
    await expect(draft).toBeHidden();
    await expect(scene).toHaveAttribute("data-window", id!);
    await scene.getByRole("button", { name: "最小化" }).click();
    await blender.click();
    await expect(canvas).toBeVisible();
    await canvas.click();
    await canvas.press("F12");
    await expect(output).toBeVisible({ timeout: 15000 });
    await expect(output).toHaveJSProperty("width", 1280);
    await expect(render).not.toHaveAttribute("data-window", firstResult!);
    await page.getByRole("button", { name: "应用程序托盘" }).click();
    page.once("dialog", dialog => dialog.accept());
    await page.getByRole("button", { name: "退出 Blender" }).click();
    await expect(page.locator(".obs-native, .obs-display")).toHaveCount(0);
    await expect(blender).toBeEnabled();
    await subject.click();
    await expect(draft).toHaveValue("在渲染窗口续写");
    expect(errors).toEqual([]);
    expect(streams.filter(stream => stream.frames > 0).length).toBeGreaterThanOrEqual(3);
    console.log("逐窗收帧与键鼠消息数", streams);
  } catch (error) {
    console.error(runtime.logs().slice(-2600));
    if (!page.isClosed()) await page.screenshot({ path: test.info().outputPath("failure.png") });
    throw error;
  }
});
