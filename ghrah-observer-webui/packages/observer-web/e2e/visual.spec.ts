// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// 观察端视觉回归：4 个关键界面 × 2 种宽度 × 2 档字号，另加侧边栏收起状态。
//
// 数据来自 @ghrah/mock-server 的 demo 场景，并用 --replay-on-connect 保证“页面晚连也能
// 拿到完整状态”，因此截图不依赖等待时长；--no-chains 关掉了随时间追加的 ActionChain
// 事件，节点数量固定。时间文本（ActionChain 节点的 HH:MM:SS）在截图时用 mask 遮掉。
//
// 基线目录：e2e/visual.spec.ts-snapshots/（Playwright 默认命名，含平台后缀）。
// 更新基线：pnpm test:visual:update；基线差异必须在改动说明里逐一确认。

import { expect, test, type Locator, type Page } from "@playwright/test";

const VIEWPORTS = [
  { name: "wide", width: 1600, height: 900 },
  { name: "narrow", width: 1024, height: 800 },
] as const;

// 1 = 100%，1.1 = 110%；字号由 localStorage 的 ghrah-font-scale 驱动。
const SCALES = ["1", "1.1"] as const;

interface PrepareOptions {
  scale?: string;
  sidebar?: "left-collapsed" | "both-collapsed";
  theme?: "light" | "dark";
}

async function prepare(page: Page, options: PrepareOptions = {}) {
  await page.addInitScript(({ scale, sidebar, theme }) => {
    localStorage.clear();
    localStorage.setItem("theme", theme ?? "light");
    // 固定中文，避免 runner 的 navigator.language 不同导致截图文本漂移
    localStorage.setItem("ghrah-locale", "zh-CN");
    if (scale) localStorage.setItem("ghrah-font-scale", scale);
    if (sidebar) localStorage.setItem("ghrah.workspace.room-sidebar.collapsed", "1");
    if (sidebar === "both-collapsed") {
      localStorage.setItem("ghrah.workspace.context-sidebar.collapsed", "1");
    }
  }, options);
}

/** 打开页面并选中唯一的 project；选中后房间列表与 Agent 列表才会渲染。 */
async function openProject(page: Page) {
  await page.goto("/");
  const project = page.locator(".project-item").first();
  await expect(project).toBeVisible();
  await project.click();
  await expect(page.locator(".room-list-row")).toHaveCount(4);
  await expect(page.locator(".agent-list li")).toHaveCount(4);
  // demo 场景的 HITL 在启动后约 12.6s 才产生；摘要条出现即视为事件已到，避免截图卡在中间态。
  await expect(page.locator(".hitl-bar")).toBeVisible();
}

async function shot(page: Page, name: string, extraMask: Locator[] = []) {
  // 截图前把鼠标移到固定位置，避免残留 hover 态造成差异。
  await page.mouse.move(1580, 10);
  await expect(page).toHaveScreenshot(`${name}.png`, {
    mask: [
      page.locator(
        ".ac-node-meta, .ac-detail-meta, .tc-time, .tc-elapsed, .entry-meta time, [data-status=waiting_hitl] .tc-foot",
      ),
      ...extraMask,
    ],
  });
}

for (const viewport of VIEWPORTS) {
  for (const scale of SCALES) {
    test.describe(`${viewport.name} ${viewport.width}×${viewport.height} @ ${Math.round(Number(scale) * 100)}%`, () => {
      test.use({ viewport: { width: viewport.width, height: viewport.height } });

      test.beforeEach(async ({ page }) => {
        await prepare(page, { scale });
      });

      test("dashboard：选中 project 的空工作区", async ({ page }) => {
        await openProject(page);
        await shot(page, `${viewport.name}-${scale}-dashboard`);
      });

      test("chat：room 会话", async ({ page }) => {
        await openProject(page);
        await page.locator(".room-list-row", { hasText: "backend" }).click();
        await expect(page.locator('.turn-card[data-status="rolled_back"]')).toBeVisible();
        await expect(page.locator('.turn-card[data-status="waiting_hitl"] .tc-wait')).toBeVisible();
        await shot(page, `${viewport.name}-${scale}-chat`);
      });

      test("action-chain：Agent 的 ActionChain", async ({ page }) => {
        await openProject(page);
        if (viewport.name === "narrow")
          await page.setViewportSize({ width: 1600, height: viewport.height });
        await page.locator(".agent-list li", { hasText: "architect" }).click();
        if (viewport.name === "narrow")
          await page.setViewportSize({ width: viewport.width, height: viewport.height });
        await expect(page.locator(".workspace-tab", { hasText: "architect" })).toBeVisible();
        // 分支投影在 HITL 之后（约 13.8s）到达，等 retry-2 出现再截图
        await expect(page.locator(".chain-branch-select")).toContainText("retry-2");
        await expect(page.locator(".ac-node")).toHaveCount(1);
        await shot(page, `${viewport.name}-${scale}-action-chain`);
      });

      test("settings：Project 设置", async ({ page }) => {
        await openProject(page);
        await page.locator(".project-fixed-nav .sidebar-row", { hasText: "Project 设置" }).click();
        await expect(page.locator(".workspace-tab", { hasText: "设置" })).toBeVisible();
        // mock 未实现 shell-allow，错误内容的请求路径含随机项目 ID。
        const shellAllowError = page.locator(".project-settings-section").getByRole("alert");
        await expect(shellAllowError).toContainText("/shell-allow");
        await shot(page, `${viewport.name}-${scale}-settings`, [shellAllowError]);
      });
    });
  }
}

// 侧边栏三态：展开态由上面的 dashboard 基线覆盖，这里补收起与双收起。
test.describe("侧边栏收起状态（1600×900 / 100%）", () => {
  test.use({ viewport: { width: 1600, height: 900 } });

  test("左侧收起", async ({ page }) => {
    await prepare(page, { scale: "1", sidebar: "left-collapsed" });
    await openProject(page);
    await shot(page, "wide-1-sidebar-left-collapsed");
  });

  test("两侧都收起", async ({ page }) => {
    await prepare(page, { scale: "1", sidebar: "both-collapsed" });
    await openProject(page);
    await shot(page, "wide-1-sidebar-both-collapsed");
  });
});

for (const theme of ["light", "dark"] as const) {
  test(`Room：${theme} 等待卡、投递及聚焦输入区`, async ({ page }) => {
    await prepare(page, { theme });
    await openProject(page);
    await page.locator(".room-list-row", { hasText: "backend" }).click();
    const waiting = page.locator('.turn-card[data-status="waiting_hitl"]');
    await expect(waiting.locator(".tc-wait")).toBeVisible();
    await expect(page.locator(".delivery-list").first()).toBeVisible();
    const input = page.locator(".chat-composer textarea");
    await input.fill("整理联调结果\n请复核投递和审批状态");
    await waiting.scrollIntoViewIfNeeded();
    await shot(page, `${theme}-room-focused`);
  });

  test(`ActionChain：${theme} 已选节点和详情`, async ({ page }) => {
    await prepare(page, { theme });
    await openProject(page);
    await page.locator(".agent-list li", { hasText: "architect" }).click();
    await expect(page.locator(".chain-branch-select")).toContainText("retry-2");
    await page.locator(".ac-node").first().click();
    await expect(page.locator(".ac-detail-header")).toBeVisible();
    await shot(page, `${theme}-chain-detail`);
  });
}
