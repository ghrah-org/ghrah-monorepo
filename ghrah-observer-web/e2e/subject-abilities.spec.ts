import { expect, test } from "@playwright/test";
import { execFile } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import { root, start } from "./observer-runtime.ts";

test("实例设置在 Core Ability 和 Subject Agent 模板之间切换", async ({ page, request }) => {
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
    await install("1.0.0");
    const lock = await readFile(join(installRoot, "example/report/1.0.0.lock.yaml"), "utf8");
    const digest = lock.match(/^package_digest: (sha256:[0-9a-f]{64})$/m)?.[1];
    if (!digest) throw new Error("测试执行许可缺少包摘要");
    const sample = await readFile(join(root, "examples/subject-abilities.toml"), "utf8");
    await writeFile(manifest, sample.replaceAll("../ghrah-", `${root}ghrah-`)
      .replace('".ghrah-data/subject-project"', JSON.stringify(join(directory, "subject")))
      .replace('".ghrah-data/abilities"', JSON.stringify(installRoot))
      .replace('".ghrah-data/core-management"', JSON.stringify(coreData))
      .replace("[settings.core-abilities]\n",
        `[settings.core-abilities]\nexecution_trust = { python_readonly = [{ package = "example.report", version = "1.0.0", member = "render", digest = "${digest}" }] }\n`)
      .replace("[settings.agentconf-client]\n",
        `[settings.agentconf-client]\nagentconf_db_path = ${JSON.stringify(join(directory, "agentconf.db"))}\n`));
    await promisify(execFile)(join(root, ".venv/bin/python"), ["-c", `
import sys
from pathlib import Path
from ghrah.agents.directory import AgentTemplate
from ghrah.core import open_core

with open_core(Path(sys.argv[1]) / "core.sqlite3", templates=(AgentTemplate("test"),)) as core:
    core.agents.create("示例 Agent", "test")
`, coreData], { cwd: root });

    runtime = await start(manifest, socket);
    await page.goto(runtime.url);
    const catalog = await (await request.get(`${runtime.url}/observer/directory`)).json();
    const manager = catalog.nodes.find((node: { id: string }) => node.id === "subject.agent-manager");
    const [project, navigation, instance, settings, templates, abilities, connections] =
      catalog.nodes.filter((node: { id: string }) => node.id !== "subject.agent-manager");
    expect(catalog.nodes).toHaveLength(8);
    expect(project).toMatchObject({
      id: "project.management", slot: "main",
      module: expect.stringMatching(/^\/components\/subject\/project-[0-9a-f]{64}\.js$/),
    });
    expect(manager).toMatchObject({
      slot: "agent-manager", parent: { id: project.id, owner: project.owner },
      module: expect.stringMatching(/^\/components\/subject-agent-manager\/agent-manager-[0-9a-f]{64}\.js$/),
    });
    expect(navigation).toMatchObject({
      id: "subject.navigation", slot: "navigation", parent: { id: project.id, owner: project.owner },
    });
    expect(instance).toMatchObject({
      id: "subject.instance-management", slot: "instance", parent: { id: navigation.id, owner: navigation.owner },
    });
    expect(settings).toMatchObject({
      id: "subject.settings", slot: "settings", parent: { id: instance.id, owner: instance.owner },
    });
    expect(templates).toMatchObject({
      id: "subject.agent-templates", slot: "agent-templates", parent: { id: settings.id, owner: settings.owner },
    });
    expect(abilities).toMatchObject({
      id: "core.ability-management", slot: "ability", parent: { id: settings.id, owner: settings.owner },
    });
    expect(connections).toMatchObject({
      id: "agentconf.connections", slot: "connections", parent: { id: settings.id, owner: settings.owner },
    });
    expect(new Set(catalog.nodes.map((node: { owner: string }) => node.owner)).size).toBe(8);

    const subjectChoices = `${runtime.url}/api/subject/project/ability-choices`;
    const coreCatalog = `${runtime.url}/api/core/ability/catalog-groups`;
    const coreChoices = `${runtime.url}/api/core/ability/catalog-list`;
    const choices = async (url = subjectChoices) => {
      const options: { package: string; version: string; member: string; kind: string }[] = [];
      let cursor = null;
      do {
        const response = await request.post(url, { data: { cursor } });
        expect(response.ok()).toBe(true);
        const result = await response.json();
        options.push(...result.items);
        cursor = result.next_cursor;
      } while (cursor);
      return options;
    };
    const initialChoices = await choices();
    expect(await choices(coreChoices)).toEqual(initialChoices);
    expect(initialChoices).toEqual(expect.arrayContaining([
      expect.objectContaining({ package: "example.report", version: "1.0.0", member: "render", kind: "operation", declarable: true }),
      expect.objectContaining({ package: "example.report", version: "1.0.0", member: "report-guide", kind: "skill" }),
      expect.objectContaining({ package: "ghrah.core", member: "branch_info", kind: "operation" }),
      expect.objectContaining({ package: "ghrah.core", member: "conversation", requirement: "conversation_model", executable: false }),
      expect.objectContaining({ package: "ghrah.core", member: "end_task", executable: true }),
      expect.objectContaining({ package: "ghrah.fs", member: "read_file", executable: true }),
      expect.objectContaining({ package: "ghrah.fs", member: "write_file", executable: true }),
    ]));

    const entry = page.locator(".project-profile .instance-menu-trigger");
    const abilityEntry = page.getByRole("menuitem", { name: "能力管理", exact: true });
    const openAbility = async () => {
      await entry.click();
      await expect(abilityEntry).toBeEnabled();
      await abilityEntry.click();
    };
    const dialog = page.getByRole("dialog", { name: "实例设置", exact: true });
    const nav = dialog.getByRole("navigation", { name: "实例设置导航" });
    const abilityNav = nav.getByRole("button", { name: "Ability 配置" });
    const templateNav = nav.getByRole("button", { name: "Agent 模板" });
    await expect(abilityEntry).toBeHidden();
    await openAbility();
    await expect(dialog).toBeVisible();
    await expect(nav.getByRole("button")).toHaveCount(5);
    await expect(nav.getByRole("button", { name: "模型与 MCP", exact: true })).toBeEnabled();
    expect(await dialog.evaluate((element) => element.parentElement?.matches(".subject-project > .project-settings-layer"))).toBe(true);
    await test.step("实例设置弹窗和嵌入页同步消费公共字号、间距及配色", async () => {
      const theme = await page.addStyleTag({ content: `:root {
        --ghrah-ui-color-canvas: #182534;
        --ghrah-ui-color-surface: #f3f5f7;
        --ghrah-ui-font-family: serif;
        --ghrah-ui-font-size-body: 1rem;
        --ghrah-ui-font-size-page-title: 1.5rem;
        --ghrah-ui-space-text-6: 1em;
      }` });
      const heading = dialog.locator(".instance-settings-toolbar h1");
      const ability = dialog.getByRole("region", { name: "能力管理", exact: true });
      await expect(dialog).toHaveCSS("background-color", "rgb(24, 37, 52)");
      await expect(heading).toHaveCSS("font-size", "24px");
      await expect(abilityNav).toHaveCSS("column-gap", "16px");
      await expect(ability).toHaveCSS("font-family", "serif");
      await expect(ability).toHaveCSS("font-size", "16px");
      await expect(ability.getByRole("searchbox", { name: "搜索能力包" })).toHaveCSS("padding-inline-start", "16px");
      await expect(dialog.locator(".ability-package").first()).toHaveCSS("background-color", "rgb(243, 245, 247)");
      await templateNav.click();
      const templates = dialog.getByRole("region", { name: "Agent 模板管理" });
      await expect(templates).toHaveCSS("font-family", "serif");
      await expect(templates).toHaveCSS("font-size", "16px");
      await expect(templates.getByRole("button", { name: "新建模板" })).toHaveCSS("padding-inline-start", "16px");
      await abilityNav.click();
      await theme.evaluate((element) => element.remove());
    });
    for (const size of [{ width: 1280, height: 720 }, { width: 390, height: 570 }]) {
      await page.setViewportSize(size);
      await expect.poll(() => dialog.boundingBox()).toEqual({ ...size, x: 0, y: 0 });
    }
    await nav.getByRole("button", { name: "目录与存储", exact: true }).click();
    const locations = dialog.getByRole("region", { name: "生效数据路径" });
    await expect(locations.getByText(join(directory, "subject/project.sqlite3"), { exact: true })).toBeVisible();
    await expect(locations.getByText(join(directory, "subject/projects"), { exact: true })).toBeVisible();
    await expect(locations.getByText(join(coreData, "core.sqlite3"), { exact: true })).toBeVisible();
    await expect(locations.getByText(installRoot, { exact: true })).toBeVisible();
    await expect(locations.getByText("发行版清单 · settings.subject.data_dir", { exact: true })).toBeVisible();
    await expect(dialog.getByText(manifest, { exact: true })).toBeVisible();
    await expect(dialog.getByRole("region", { name: "允许关联的目录根" })).toHaveCount(0);
    const protectedRoots = dialog.getByRole("region", { name: "受保护的目录和文件" });
    await expect(protectedRoots.getByText("自动保护 · Init 运行意图库").first()).toBeVisible();
    const content = dialog.locator(".instance-settings-content");
    expect(await content.evaluate((element) => element.scrollWidth)).toBe(await content.evaluate((element) => element.clientWidth));
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(entry).toBeFocused();

    await openAbility();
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
    const discoveryVersion = coreCard.getByRole("button", { name: /^0\.2\.0/ });
    await discoveryVersion.click();
    await coreCard.getByRole("button", { name: "search_skills", exact: true }).click();
    await expect(coreCard.getByRole("heading", { name: "search_skills", exact: true })).toBeVisible();
    await discoveryVersion.click();
    await coreCard.getByRole("button", { name: /^0\.1\.0/ }).click();
    for (const member of ["conversation", "end_task"]) {
      await coreCard.getByRole("button", { name: member, exact: true }).click();
      const memberDetail = coreCard.getByRole("region", { name: "能力成员详情" });
      await expect(memberDetail.getByRole("heading", { name: member, exact: true })).toBeVisible();
      await expect(memberDetail.getByText(member === "conversation"
        ? "需显式授权，且模型须支持纯文本回复" : "已装配执行器")).toBeVisible();
      await expect(memberDetail.getByText("未授权", { exact: true })).toBeVisible();
      await expect(memberDetail.getByRole("button", { name: "授予能力" })).toBeEnabled();
    }
    await coreCard.getByRole("button", { name: "branch_info", exact: true }).click();
    await dialog.getByRole("combobox", { name: "Agent" }).selectOption({ label: "示例 Agent" });
    await dialog.getByRole("button", { name: "授予能力" }).click();
    await dialog.getByRole("button", { name: "绑定工具" }).click();
    await expect(dialog.locator("code").filter({ hasText: "branch_info" })).toBeVisible();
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
    await search.clear();
    const zip = join(directory, "test-notes.zip");
    await promisify(execFile)(join(root, ".venv/bin/python"), ["-c", `
import sys
from zipfile import ZipFile

with ZipFile(sys.argv[1], "w") as archive:
    archive.writestr("wrapped/SKILL.md", """---
name: test-notes
description: Test notes
---
# Notes
""")
    archive.writestr("wrapped/references/examples.md", "# Example" + "x" * 70000)
`, zip], { cwd: root });
    const importButton = dialog.getByRole("button", { name: "导入能力包", exact: true });
    const importDialog = page.getByRole("dialog", { name: "导入能力包", exact: true });
    await importButton.click();
    await expect(importDialog).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(importDialog).toBeHidden();
    await expect(importButton).toBeFocused();
    for (const message of ["已安装", "已安装过"]) {
      await importButton.click();
      await importDialog.locator('input[type="file"]').setInputFiles(zip);
      const uploadResponse = page.waitForResponse((response) => response.url().endsWith("/catalog-import"));
      await importDialog.getByRole("button", { name: "导入并安装" }).click();
      const uploaded = await uploadResponse;
      expect(uploaded.ok(), await uploaded.text()).toBe(true);
      await expect(dialog.getByRole("status").filter({ hasText: message + " test-notes 0.1.0" })).toBeVisible();
      await expect(dialog.locator(".ability-package").filter({ hasText: "test-notes" })).toBeVisible();
    }
    const updatedChoices = await choices();
    expect(updatedChoices).toContainEqual(expect.objectContaining({
      package: "test-notes", version: "0.1.0", member: "test-notes", kind: "skill",
    }));
    expect(updatedChoices).not.toContainEqual(expect.objectContaining({
      package: "example.report", version: "1.1.0", member: "render", kind: "operation",
    }));
    expect(updatedChoices).toContainEqual(expect.objectContaining({
      package: "example.report", version: "1.1.0", member: "report-guide", kind: "skill",
    }));

    await templateNav.click();
    const templatePage = dialog.getByRole("region", { name: "Agent 模板管理" });
    await expect(templatePage).toBeVisible();
    await templatePage.getByRole("button", { name: "新建模板" }).click();
    let editor = dialog.getByRole("dialog", { name: "新建 Agent 模板" });
    await editor.getByRole("textbox", { name: "命名空间" }).fill("example");
    const templateName = editor.getByRole("textbox", { name: "名称", exact: true });
    await expect(templateName).toHaveAccessibleDescription("小写模板名，创建后不可修改。");
    await templateName.fill("writer");
    await editor.getByRole("textbox", { name: "显示标题" }).fill("写作助手");
    await editor.getByRole("combobox", { name: "模型端点", exact: true }).selectOption({ label: "手动输入模型名…" });
    await editor.getByRole("textbox", { name: "端点名称" }).fill("offline");
    await editor.getByRole("textbox", { name: "系统提示词" }).fill("保留首个修订的提示词");
    const addPackage = async (name: string) => {
      await editor.getByRole("button", { name: "添加能力包" }).click();
      await editor.getByRole("combobox", { name: "能力包", exact: true }).last()
        .selectOption({ label: name + " v0.1.0" });
    };
    await addPackage("ghrah.core");
    for (const name of ["conversation Operation 需要支持纯文本回复的模型", "end_task Operation"]) {
      const checkbox = editor.getByRole("checkbox", { name, exact: true });
      await expect(checkbox).not.toBeChecked();
      await checkbox.check();
    }
    await editor.getByRole("checkbox", { name: "branch_info Operation" }).check();
    await addPackage("ghrah.fs");
    await editor.getByRole("checkbox", { name: "read_file Operation" }).check();
    await editor.getByText("已选成员的默认绑定").click();
    await editor.getByRole("checkbox", { name: "默认绑定 read_file" }).check();
    await editor.getByLabel("默认工具名 read_file").fill("inspect_file");
    await expect(editor.getByRole("checkbox", { name: "write_file Operation" })).toBeEnabled();
    await addPackage("test-notes");
    await editor.getByRole("checkbox", { name: "test-notes Skill" }).check();

    await editor.getByRole("button", { name: "取消" }).click();
    const discard = dialog.getByRole("alertdialog", { name: "放弃模板编辑" });
    await expect(discard).toBeVisible();
    await discard.getByRole("button", { name: "继续编辑" }).click();
    await expect(editor.getByRole("textbox", { name: "显示标题" })).toHaveValue("写作助手");
    await expect(editor.getByRole("checkbox", { name: "test-notes Skill" })).toBeChecked();
    await editor.getByRole("button", { name: "保存模板" }).click();
    await expect(templatePage.getByRole("button", { name: "查看 example.writer v1" })).toBeVisible();
    await templatePage.getByRole("button", { name: "编辑", exact: true }).click();
    editor = dialog.getByRole("dialog", { name: "编辑 Agent 模板" });
    await expect(editor.getByRole("checkbox", { name: /conversation Operation/ })).toBeChecked();
    await editor.getByText("已选成员的默认绑定").click();
    const selected = editor.getByRole("list", { name: "已选成员" });
    await expect(selected.getByText("ghrah.core · 0.1.0 · branch_info")).toBeVisible();
    await expect(selected.getByText("ghrah.core · 0.1.0 · conversation")).toHaveCount(0);
    await expect(selected.getByText("ghrah.core · 0.1.0 · end_task")).toBeVisible();
    await expect(selected.getByText("ghrah.fs · 0.1.0 · read_file")).toBeVisible();
    await expect(selected.getByLabel("默认工具名 read_file")).toHaveValue("inspect_file");
    await editor.getByRole("textbox", { name: "系统提示词" }).fill("第二个修订");
    await editor.getByRole("button", { name: "保存模板" }).click();
    await expect(templatePage.getByRole("button", { name: "查看 example.writer v2" })).toBeVisible();
    await templatePage.getByRole("checkbox", { name: "显示全部版本" }).check();
    await templatePage.getByRole("button", { name: "查看 example.writer v1" }).click();
    await expect(templatePage.getByText("保留首个修订的提示词")).toBeVisible();
    await templatePage.getByRole("button", { name: "归档", exact: true }).click();
    await dialog.getByRole("button", { name: "确认归档" }).click();
    await expect(templatePage.getByRole("button", { name: /查看 example\.writer/ })).toHaveCount(0);
    await templatePage.getByRole("checkbox", { name: "显示已归档" }).check();
    await expect(templatePage.getByRole("button", { name: "查看 example.writer v2" })).toBeVisible();

    await runtime.control("stop", "subject-agent-templates");
    await expect(templateNav).toBeDisabled();
    await expect(abilityNav).toHaveAttribute("aria-current", "page");
    await expect(templatePage).toHaveCount(0);
    await runtime.control("start", "subject-agent-templates");
    await expect(templateNav).toBeEnabled();
    await expect(abilityNav).toHaveAttribute("aria-current", "page");
    await dialog.getByRole("button", { name: "关闭实例设置" }).click();
    await entry.click();
    await page.getByRole("menuitem", { name: "Agent 模板设置" }).click();
    await expect(templateNav).toHaveAttribute("aria-current", "page");
    await abilityNav.click();

    await runtime.control("stop", "subject-agent-templates");
    await runtime.control("stop", "subject-settings");
    await expect(dialog).toBeHidden();
    await expect(entry).toBeVisible();
    await entry.click();
    await expect(abilityEntry).toBeDisabled();
    await page.keyboard.press("Escape");
    expect((await request.post(coreCatalog, { data: {} })).status()).toBe(404);
    expect((await request.post(coreChoices, { data: {} })).status()).toBe(404);
    expect(await choices()).toEqual(updatedChoices);
    await runtime.control("start", "subject-settings");
    await runtime.control("start", "subject-agent-templates");
    await openAbility();
    await expect(dialog.getByText("example.report", { exact: true })).toBeVisible();

    await runtime.control("stop", "core-abilities");
    await expect(dialog).toBeVisible();
    await expect(abilityNav).toBeDisabled();
    expect((await request.post(coreChoices, { data: {} })).status()).toBe(404);
    await expect(templateNav).toHaveAttribute("aria-current", "page");
    const unavailable = await request.post(subjectChoices, { data: {} });
    expect(unavailable.status()).toBe(503);
    expect(await unavailable.json()).toMatchObject({ error: "PROVIDER_UNAVAILABLE" });
    expect((await request.post(`${runtime.url}/api/subject/project/project-list`, { data: {} })).ok()).toBe(true);
    await runtime.control("start", "core-abilities");
    expect(await choices()).toEqual(updatedChoices);
    await expect(abilityNav).toBeEnabled();
    expect(await choices(coreChoices)).toEqual(updatedChoices);
    await abilityNav.click();
    await coreCard.getByRole("button", { name: /ghrah\.core/ }).click();
    await coreCard.getByRole("button", { name: /^0\.1\.0/ }).click();
    await coreCard.getByRole("button", { name: "branch_info", exact: true }).click();
    await expect(dialog.getByRole("button", { name: "解除绑定" })).toBeVisible();
    await dialog.getByRole("button", { name: "撤销授权" }).click();
    await expect(dialog.getByText("未授权", { exact: true })).toBeVisible();
    await expect(dialog.getByRole("button", { name: "解除绑定" })).toHaveCount(0);
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});

test("Core 发行版可以单独打开能力管理", async ({ page }) => {
  const directory = await mkdtemp(join(tmpdir(), "ghrah-core-standalone-"));
  let runtime;
  try {
    const manifest = join(directory, "single.toml");
    await writeFile(manifest, `
schema = 1
version = "0.3.0-core-observer"
services = ["names", "observer", "core-abilities"]
components = [
    "${root}ghrah-kernel/component.toml",
    "${root}ghrah-observer-backend/component.toml",
    "${root}ghrah-observer-web/component.toml",
    "${root}ghrah-web-style/component.toml",
    "${root}ghrah-core/core-management.toml",
]

[ready_dependencies]
core-abilities = ["observer"]

[settings.core-abilities]
data_dir = ${JSON.stringify(join(directory, "core"))}
publish_web = true

[settings.observer]
web_root = "ghrah-observer-web/dist"
style_root = "ghrah-web-style/dist"

[settings.observer.asset_roots]
core-abilities = "ghrah-core/web/dist"

[[access]]
subject = "core-abilities"
resource = "observer"
actions = ["register"]

[[access]]
subject = "observer"
resource = "core-abilities"
actions = [
  "catalog_groups", "catalog_member", "catalog_profile", "catalog_reload", "agent_list",
  "ability_host_configure",
  "ability_inspect", "ability_grant", "ability_revoke", "ability_bind", "ability_unbind",
  "ability_bindings", "ability_bindings_replace",
  "catalog_import_status",
]
`);
    runtime = await start(manifest, join(directory, "control.sock"));
    expect((await page.request.post(`${runtime.url}/api/core/ability/catalog-list`, { data: {} })).status()).toBe(404);
    await page.emulateMedia({ colorScheme: "dark" });
    await page.goto(runtime.url);
    const open = page.getByRole("button", { name: "能力管理", exact: true });
    await expect(open).toHaveCSS("font-size", "14px");
    await expect(open).toHaveCSS("padding-inline-start", "10.5px");
    await open.click();
    const dialog = page.getByRole("dialog", { name: "能力管理", exact: true });
    await expect(dialog.getByText("ghrah.core", { exact: true })).toBeVisible();
    expect(await dialog.evaluate((element) => element.parentElement === document.body)).toBe(true);
    await expect(dialog).toHaveCSS("background-color", "rgb(16, 19, 18)");
    await expect(dialog.locator(".core-ability-page")).toHaveCSS("font-size", "14px");
    await page.addStyleTag({ content: `:root {
      --ghrah-ui-color-canvas: #182534;
      --ghrah-ui-font-size-body: 1rem;
      --ghrah-ui-space-text-6: 1em;
    }` });
    await expect(dialog).toHaveCSS("background-color", "rgb(24, 37, 52)");
    await expect(dialog.locator(".core-ability-page")).toHaveCSS("font-size", "16px");
    await expect(dialog.getByRole("searchbox", { name: "搜索能力包" })).toHaveCSS("padding-inline-start", "16px");
    await expect(dialog.getByRole("button", { name: "导入能力包" })).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(open).toBeFocused();
  } finally {
    await runtime?.stop();
    await rm(directory, { recursive: true, force: true });
  }
});
