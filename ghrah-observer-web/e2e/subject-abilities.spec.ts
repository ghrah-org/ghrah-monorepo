import { expect, test } from "@playwright/test";
import { execFile } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import { root, start } from "./observer-runtime.ts";

test("Core 能力管理挂在 Subject 实例管理下，面板覆盖整个视口", async ({ page, request }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-abilities-"));
  const manifest = join(directory, "test.toml");
  const socket = join(directory, "control.sock");
  let runtime;
  try {
    const coreData = join(directory, "core");
    const installRoot = join(directory, "installed");
    const install = (version: string) => promisify(execFile)(join(root, ".venv/bin/python"), [
      join(root, "ghrah-core/tests/fixtures/install_ability.py"), installRoot, version,
    ], { cwd: root });
    const sample = await readFile(join(root, "examples/subject-abilities.toml"), "utf8");
    await writeFile(manifest, sample.replaceAll("../ghrah-", `${root}ghrah-`)
      .replace('".ghrah-data/subject-project"', JSON.stringify(join(directory, "subject")))
      .replace('".ghrah-data/abilities"', JSON.stringify(installRoot))
      .replace('".ghrah-data/core-management"', JSON.stringify(coreData)));
    await install("1.0.0");
    await promisify(execFile)(join(root, ".venv/bin/python"), ["-c", `
import sys
from pathlib import Path
from ghrah_core import open_core
from ghrah_core.agent_directory import AgentTemplate

with open_core(Path(sys.argv[1]) / "core.sqlite3", templates=(AgentTemplate("test"),)) as core:
    core.agents.create("示例 Agent", "test")
`, coreData], { cwd: root });

    runtime = await start(manifest, socket);
    await page.goto(runtime.url);
    const catalog = await (await request.get(`${runtime.url}/observer/directory`)).json();
    const [project, navigation, instance, abilities] = catalog.nodes;
    expect(catalog.nodes).toHaveLength(4);
    expect(project).toMatchObject({ id: "project.management", slot: "main" });
    expect(navigation).toMatchObject({
      id: "subject.navigation", slot: "navigation", parent: { id: project.id, owner: project.owner },
    });
    expect(instance).toMatchObject({
      id: "subject.instance-management", slot: "instance", parent: { id: navigation.id, owner: navigation.owner },
    });
    expect(abilities).toMatchObject({
      id: "core.ability-management", slot: "ability", parent: { id: instance.id, owner: instance.owner },
    });
    expect(new Set(catalog.nodes.map((node: { owner: string }) => node.owner)).size).toBe(4);

    const subjectChoices = `${runtime.url}/api/subject/project/ability-choices`;
    const coreCatalog = `${runtime.url}/api/core/ability/catalog-groups`;
    const choices = async () => {
      const options: { package: string; version: string; member: string; kind: string }[] = [];
      let cursor = null;
      do {
        const response = await request.post(subjectChoices, { data: { cursor } });
        expect(response.ok()).toBe(true);
        const result = await response.json();
        options.push(...result.items);
        cursor = result.next_cursor;
      } while (cursor);
      return options;
    };
    const initialChoices = await choices();
    expect(initialChoices).toEqual(expect.arrayContaining([
      expect.objectContaining({ package: "example.report", version: "1.0.0", member: "render", kind: "operation" }),
      expect.objectContaining({ package: "example.report", version: "1.0.0", member: "report-guide", kind: "skill" }),
      expect.objectContaining({ package: "ghrah.core", member: "session_info", kind: "operation" }),
    ]));
    expect(initialChoices.some((choice) => choice.member === "conversation")).toBe(false);

    const secondColumn = page.getByRole("region", { name: "Project 管理" }).locator(".project-navigation");
    const entry = secondColumn.getByRole("button", { name: "实例管理" });
    const abilityEntry = secondColumn.getByRole("button", { name: "能力管理", exact: true });
    const dialog = page.getByRole("dialog", { name: "能力管理" });
    await expect(abilityEntry).toBeHidden();
    await entry.click();
    await abilityEntry.click();
    await expect(dialog).toBeVisible();
    expect(await dialog.evaluate((element) => element.parentElement === document.body)).toBe(true);
    for (const size of [{ width: 1280, height: 720 }, { width: 390, height: 570 }]) {
      await page.setViewportSize(size);
      await expect.poll(() => dialog.boundingBox()).toEqual({ ...size, x: 0, y: 0 });
    }
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(abilityEntry).toBeFocused();

    await abilityEntry.click();
    const coreCard = dialog.locator(".ability-package").filter({ hasText: "ghrah.core" });
    const reportCard = dialog.locator(".ability-package").filter({ hasText: "example.report" });
    const search = dialog.getByRole("searchbox", { name: "搜索能力包" });
    await search.fill("report");
    await expect(reportCard).toBeVisible();
    await expect(coreCard).toHaveCount(0);
    await search.clear();
    const filter = dialog.getByRole("group", { name: "筛选" });
    await filter.getByRole("button", { name: "已安装" }).click();
    await expect(coreCard).toHaveCount(0);
    await filter.getByRole("button", { name: "全部" }).click();
    await dialog.getByRole("group", { name: "目录视图" }).getByRole("button", { name: "平铺" }).click();
    await expect(dialog.locator(".ability-section-head")).toHaveCount(0);
    await dialog.getByRole("group", { name: "排序" }).getByRole("button", { name: "成员数" }).click();
    await coreCard.getByRole("button", { name: /ghrah\.core/ }).click();
    await coreCard.getByRole("button", { name: "session_info", exact: true }).click();
    await dialog.getByRole("combobox", { name: "Agent" }).selectOption({ label: "示例 Agent" });
    await dialog.getByRole("button", { name: "授予能力" }).click();
    await dialog.getByRole("button", { name: "绑定工具" }).click();
    await expect(dialog.locator("code").filter({ hasText: "session_info" })).toBeVisible();
    await reportCard.getByRole("button", { name: /example\.report/ }).click();
    await reportCard.getByRole("tab", { name: /Skill/ }).click();
    await reportCard.getByRole("button", { name: "review-guide", exact: true }).click();
    await expect(dialog.getByText("可授予技能内容")).toBeVisible();
    await expect(reportCard.getByText("校验通过", { exact: true })).toBeVisible();
    await expect.poll(() => dialog.locator(".ability-workspace").evaluate(
      (element) => element.scrollWidth <= element.clientWidth,
    )).toBe(true);
    await search.fill("report");
    await install("1.1.0");
    await dialog.getByRole("button", { name: "重新加载能力包" }).click();
    await expect(search).toHaveValue("report");
    await expect(dialog.getByText("1.1.0", { exact: true })).toBeVisible();
    const updatedChoices = await choices();
    expect(updatedChoices).toContainEqual(expect.objectContaining({
      package: "example.report", version: "1.1.0", member: "render", kind: "operation",
    }));

    await runtime.control("disable", "subject-instance-settings");
    await expect(dialog).toBeHidden();
    await expect(entry).toBeHidden();
    expect((await request.post(coreCatalog, { data: {} })).status()).toBe(404);
    expect(await choices()).toEqual(updatedChoices);
    await runtime.control("enable", "subject-instance-settings");
    await entry.click();
    await abilityEntry.click();
    await expect(dialog.getByText("example.report", { exact: true })).toBeVisible();

    await runtime.control("disable", "core-abilities");
    await expect(dialog).toBeHidden();
    const unavailable = await request.post(subjectChoices, { data: {} });
    expect(unavailable.status()).toBe(503);
    expect(await unavailable.json()).toMatchObject({ error: "PROVIDER_UNAVAILABLE" });
    expect((await request.post(`${runtime.url}/api/subject/project/project-list`, { data: {} })).ok()).toBe(true);
    await runtime.control("enable", "core-abilities");
    expect(await choices()).toEqual(updatedChoices);
    await expect(entry).toBeVisible();
    if (await entry.getAttribute("aria-expanded") === "false") await entry.click();
    await abilityEntry.click();
    await coreCard.getByRole("button", { name: /ghrah\.core/ }).click();
    await coreCard.getByRole("button", { name: "session_info", exact: true }).click();
    await expect(dialog.getByRole("button", { name: "解除绑定" })).toBeVisible();
    await dialog.getByRole("button", { name: "撤销授权" }).click();
    await expect(dialog.getByText("未授权", { exact: true })).toBeVisible();
    await expect(dialog.getByRole("button", { name: "解除绑定" })).toHaveCount(0);
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
