import { expect, test } from "@playwright/test";
import { randomBytes } from "node:crypto";
import { mkdir, mkdtemp, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { root, start } from "./observer-runtime.ts";

const dock = fileURLToPath(new URL("fixtures/dock/", import.meta.url));
const broken = fileURLToPath(new URL("fixtures/broken-dock/", import.meta.url));

test("实例能力坞按贡献显示模块页面，并在坏模块、撤回与重启时保持宿主可用", async ({ page, request }) => {
  test.setTimeout(120_000);
  const directory = await mkdtemp(join(tmpdir(), "ghrah-dock-"));
  const socket = process.platform === "win32"
    ? `\\\\.\\pipe\\ghrah-${randomBytes(16).toString("hex")}`
    : join(directory, "control.sock");
  let runtime;
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  try {
    await mkdir(directory, { recursive: true });
    const sample = await readFile(join(root, "examples/subject-project.toml"), "utf8");
    const manifest = join(directory, "test.toml");
    const portableRoot = root.replaceAll("\\", "/");
    const configured = sample.replaceAll("../ghrah-", `${portableRoot}ghrah-`)
      .replace('".ghrah-data/subject-project"', JSON.stringify(join(directory, "subject-data")))
      .replace(`"${portableRoot}ghrah-subject/component.toml",`,
        `"${portableRoot}ghrah-subject/component.toml", ${JSON.stringify(join(dock, "component.toml"))}, ${JSON.stringify(join(broken, "component.toml"))},`)
      .replace('subject = "ghrah-subject/web/dist"',
        `subject = "ghrah-subject/web/dist"\ndock = ${JSON.stringify(dock)}\nbroken = ${JSON.stringify(broken)}`);
    await writeFile(manifest, configured + `
[[access]]
subject = "dock"
resource = "observer"
actions = ["register"]

[[access]]
subject = "broken"
resource = "observer"
actions = ["register"]
`);
    runtime = await start(manifest, socket);
    await page.goto(runtime.url);
    const subject = page.locator("section.subject-project");
    const navigation = subject.getByRole("navigation", { name: "实例能力" });
    const detail = subject.getByRole("region", { name: "项目详情" });
    const workspace = subject.locator(".project-workspace");
    const create = page.getByRole("dialog", { name: "创建项目" });

    await expect(subject).toHaveAttribute("aria-label", "Project 管理");
    await expect(navigation).toHaveCount(0);
    await subject.getByRole("button", { name: "新建项目" }).click();
    await create.getByRole("textbox", { name: "新项目名称" }).fill("节点项目");
    await create.getByRole("button", { name: "创建项目", exact: true }).click();
    await expect(detail.getByRole("heading", { name: "节点项目" })).toBeVisible();
    const widthWithoutDock = (await workspace.boundingBox())?.width ?? 0;

    await test.step("模块发布后出现入口，顺序由登记决定，坏导出不影响其他贡献", async () => {
      await runtime?.control("start", "dock");
      await expect(navigation.getByRole("button")).toHaveText(["自进化", "质检"]);
      expect((await workspace.boundingBox())?.width ?? 0).toBeLessThan(widthWithoutDock);
      await expect(detail.getByRole("heading", { name: "节点项目" })).toBeVisible();
      await runtime?.control("start", "broken");
      await expect.poll(async () => {
        const response = await request.get(`${runtime?.url}/observer/directory`);
        const catalog = await response.json();
        return catalog.contributions.map((entry: { id: string }) => entry.id);
      }).toContain("unavailable");
      await expect(navigation.getByRole("button")).toHaveText(["自进化", "质检"]);
      expect(pageErrors).toEqual([]);
    });

    await test.step("模块页面独立挂载，切换时卸载，点击项目头像回到原项目", async () => {
      const evolution = navigation.getByRole("button", { name: "自进化", exact: true });
      const quality = navigation.getByRole("button", { name: "质检", exact: true });
      await evolution.click();
      await expect(subject).toHaveAttribute("aria-label", "自进化");
      await expect(evolution).toHaveAttribute("aria-pressed", "true");
      await expect(subject.getByRole("heading", { name: "自进化工作台" })).toBeVisible();
      await expect(detail).toBeHidden();
      await subject.getByRole("button", { name: "点击 0" }).click();
      await expect(subject.getByRole("button", { name: "点击 1" })).toBeVisible();

      await quality.click();
      await expect(quality).toHaveAttribute("aria-pressed", "true");
      await expect(evolution).toHaveAttribute("aria-pressed", "false");
      await expect(subject.getByRole("heading", { name: "质检工作台" })).toBeVisible();
      await expect(subject.locator('[data-dock-view="evolution"]')).toHaveCount(0);
      await evolution.click();
      await expect(subject.getByRole("heading", { name: "自进化工作台" })).toBeVisible();
      await expect(subject.getByRole("button", { name: "点击 0" })).toBeVisible();

      await subject.getByRole("button", { name: "节点项目", exact: true }).click();
      await expect(subject).toHaveAttribute("aria-label", "Project 管理");
      await expect(detail.getByRole("heading", { name: "节点项目" })).toBeVisible();
      await expect(evolution).toHaveAttribute("aria-pressed", "false");
      await expect(subject.getByRole("button", { name: "节点项目", exact: true })).toHaveAttribute("aria-pressed", "true");
    });

    await test.step("模块撤回时安全回到项目，重新启动后恢复入口且不自动激活", async () => {
      await navigation.getByRole("button", { name: "自进化", exact: true }).click();
      await expect(subject.getByRole("heading", { name: "自进化工作台" })).toBeVisible();
      await runtime?.control("stop", "dock");
      await expect(navigation).toHaveCount(0);
      await expect(subject).toHaveAttribute("aria-label", "Project 管理");
      await expect(detail.getByRole("heading", { name: "节点项目" })).toBeVisible();
      expect(pageErrors).toEqual([]);

      await runtime?.control("start", "dock");
      await expect(navigation.getByRole("button")).toHaveText(["自进化", "质检"]);
      await expect(navigation.getByRole("button", { name: "自进化", exact: true })).toHaveAttribute("aria-pressed", "false");
      await expect(detail.getByRole("heading", { name: "节点项目" })).toBeVisible();
      expect(pageErrors).toEqual([]);
    });
  } finally {
    await runtime?.stop();
  }
});
