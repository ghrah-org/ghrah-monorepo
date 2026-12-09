import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { build } from "esbuild";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const origin = "http://room-card.test";
let browserModule: string;
let vueModule: string;
let themeCss: string;

test.beforeAll(async () => {
  const fixture = fileURLToPath(
    new URL("fixtures/room-card/index.ts", import.meta.url),
  );
  const built = await build({
    entryPoints: [fixture],
    bundle: true,
    format: "esm",
    platform: "browser",
    write: false,
    alias: { vue: "/shell/vue.js" },
    external: ["/shell/vue.js"],
  });
  browserModule = built.outputFiles[0]!.text;
  themeCss = await readFile(new URL("../../ghrah-web-style/dist/theme.css", import.meta.url), "utf8");
  vueModule = await readFile(
    fileURLToPath(
      new URL(
        "../node_modules/vue/dist/vue.esm-browser.prod.js",
        import.meta.url,
      ),
    ),
    "utf8",
  );
});

async function show(page: Page, scenario: string, extras = "") {
  await page.route(`${origin}/**`, (route) => {
    switch (new URL(route.request().url()).pathname) {
      case "/":
        return route.fulfill({
          contentType: "text/html",
          body: '<!doctype html><html lang="en"><head><link rel="stylesheet" href="/theme.css"></head><body><div id="app"></div><script type="module" src="/fixture.js"></script></body></html>',
        });
      case "/theme.css":
        return route.fulfill({ contentType: "text/css", body: themeCss });
      case "/fixture.js":
        return route.fulfill({
          contentType: "text/javascript",
          body: browserModule,
        });
      case "/shell/vue.js":
        return route.fulfill({
          contentType: "text/javascript",
          body: vueModule,
        });
      default:
        return route.abort();
    }
  });
  await page.goto(`${origin}/?case=${scenario}${extras}`);
  await expect(page.locator(".turn-card")).toBeVisible();
}

test("已完成的轮次默认收起，键盘展开后显示原有时间线和统计，重新进入时恢复选择", async ({
  page,
}) => {
  await show(page, "summary");
  const toggle = page.getByRole("button", {
    name: "Show turn steps for Coder",
  });
  await expect(page.locator(".tc-trigger")).toHaveText("↳ reply to Ada");
  await expect(page.locator(".tc-avatar")).toHaveText("C");
  await expect(page.locator(".tc-last")).toHaveText("Durable **reply**");
  await expect(page.locator(".tc-body")).toHaveAttribute("hidden", "");
  expect(await toggle.getAttribute("aria-controls")).toBe(
    await page.locator(".tc-body").getAttribute("id"),
  );
  await toggle.focus();
  await toggle.press("Enter");
  await expect(toggle).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Hide turn steps for Coder" }),
  ).toBeFocused();
  await expect(page.locator(".node-title")).toHaveText([
    "read_file",
    "write_file",
  ]);
  await expect(page.locator(".tc-body strong")).toHaveText("reply");
  await expect(page.locator(".tc-foot")).toHaveAttribute(
    "aria-label",
    "Turn 1 · 2 steps · 6s · in 1.4k / out 200 tok · cache 50%",
  );
  await page.reload();
  await expect(page.locator(".tc-toggle")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await page.goto(`${origin}/?case=summary&room=room-2`);
  await expect(page.locator(".tc-toggle")).toHaveAttribute(
    "aria-expanded",
    "false",
  );
});

test("待审批默认展开，只显示当前轮次的审批并回调入口", async ({ page }) => {
  await show(page, "wait");
  await expect(page.locator(".tc-toggle")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await expect(page.locator(".tc-phase-text")).toHaveText(
    "Waiting for approval",
  );
  await expect(page.locator(".tc-wait")).toHaveCount(1);
  await expect(page.locator(".tc-wait")).toContainText("Confirm the change");
  await page.locator(".tc-wait-jump").click();
  await expect(page.locator("output")).toContainText('"approval":"approval-1"');
  await page.locator(".tc-toggle").press("Space");
  await page.reload();
  await expect(page.locator(".tc-toggle")).toHaveAttribute(
    "aria-expanded",
    "false",
  );
});

test("详情读取失败提供重试，空结果与加载中分别显示", async ({ page }) => {
  await show(page, "retry");
  await page.locator(".tc-toggle").click();
  await expect(page.locator(".tc-skeleton")).toHaveText("Loading steps…");
  await expect(page.getByRole("alert")).toHaveText("Failed to load steps");
  await page.locator(".tc-error button").click();
  await expect(page.locator(".tc-empty")).toHaveText("No steps recorded");
  await expect(page.locator("output")).toContainText('"detail":2');
});

test("持久回复替换流式摘要，保留卡片和展开状态", async ({ page }) => {
  await show(page, "live");
  await expect(page.locator(".tc-last")).toHaveText("Draft line");
  await expect(page.locator(".tc-phase-text")).toContainText(/generating/i);
  await page.getByRole("button", { name: "Add reply" }).click();
  await expect(page.locator(".turn-card[data-turn-id=turn-1]")).toHaveAttribute(
    "data-expanded",
    "false",
  );
  await expect(page.locator(".tc-last")).toHaveText("Durable **reply**");
  await expect(page.locator(".tc-phase-text")).toHaveText("Done");
  await page.locator(".tc-toggle").click();
  await expect(page.locator(".tc-reply")).toContainText("Durable reply");
});

test("补页按原顺序前插，并在最后一页回到节点焦点", async ({ page }) => {
  await show(page, "page");
  await page.locator(".tc-toggle").click();
  const load = page.locator(".tc-earlier button");
  await load.scrollIntoViewIfNeeded();
  await load.focus();
  const anchor = page.locator('[data-turn-node="node-2"]');
  const before = await anchor.evaluate(
    (node) => node.getBoundingClientRect().top,
  );
  await load.press("Enter");
  await expect(page.locator("[data-turn-node]")).toHaveCount(2);
  await expect(page.locator(".node-title")).toHaveText([
    "read_file",
    "write_file",
  ]);
  await expect(page.locator("[data-injection-step='2']")).toContainText(
    "Check the logs.",
  );
  await expect(anchor).toBeFocused();
  const after = await anchor.evaluate(
    (node) => node.getBoundingClientRect().top,
  );
  expect(Math.abs(after - before)).toBeLessThanOrEqual(2);
});

test("中止需确认并回读终态，取消时回到控件，恢复分支交给容器", async ({
  page,
}) => {
  await show(page, "abort");
  const abort = page.locator(".tc-abort-button");
  await abort.click();
  await expect(
    page.getByRole("dialog").getByRole("button", { name: "Cancel" }),
  ).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(abort).toBeFocused();
  await expect(page.locator("output")).toContainText('"abort":0');
  await abort.click();
  await page.getByRole("dialog").locator(".btn-danger").click();
  await expect(page.locator(".turn-card")).toHaveAttribute(
    "data-status",
    "aborted",
  );
  await expect(page.locator("output")).toContainText('"abort":1,"refresh":1');
  await expect(page.locator(".tc-recovery code")).toHaveText("branch-1");
  await page.locator(".tc-recovery button").click();
  await expect(page.locator("output")).toContainText('"recovery":1');
});

test("逐收件人投递按选择顺序去重，定位、取消和确认重试通过容器", async ({
  page,
}) => {
  await show(page, "delivery");
  const rows = page.locator(".delivery-recipient");
  await expect(rows.locator(".delivery-name")).toHaveText(["@A", "@B"]);
  const spacing = await page.addStyleTag({ content: ":root { --ghrah-ui-space-text-5: 1em }" });
  await expect(rows.first()).toHaveCSS("column-gap", "13px");
  await spacing.evaluate((element) => element.remove());
  await rows
    .last()
    .getByRole("button", { name: "Go to the turn for B" })
    .click();
  await expect(page.locator("output")).toContainText('"delivery":"turn-1"');
  await rows
    .last()
    .getByRole("button", { name: /cancel/i })
    .click();
  await expect(page.locator("output")).toContainText(
    '"delivery":"cancel:delivery-b"',
  );
  await rows.first().getByRole("button", { name: /retry/i }).click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Retry delivery" })
    .click();
  await expect(page.locator("output")).toContainText(
    '"delivery":"retry:delivery-a"',
  );
});

test("压缩轮次保留卡头徽标、用量摘要和快照展开", async ({ page }) => {
  await show(page, "compact");
  await expect(page.locator(".tc-badge--compact")).toHaveText(
    "⇕ compact · manual",
  );
  await expect(page.locator(".tc-last")).toHaveText("9000 → 3000 tok");
  await page.locator(".tc-toggle").click();
  await expect(page.locator(".node--compact .node-error")).toHaveText(
    "Still over budget after compaction.",
  );
  await page.locator(".node--compact summary").click();
  await expect(page.locator(".node-detail")).toContainText("Snapshot text");
});

for (const theme of ["light", "dark"] as const) {
  test(`${theme} 保留消息行、头像与节点语义色，窄屏和 110% 字号无横向溢出`, async ({
    page,
  }) => {
    await page.emulateMedia({ colorScheme: theme === "dark" ? "light" : "dark" });
    await show(page, "summary", `&theme=${theme}`);
    const surface = page.locator(".room-card-surface");
    await expect(surface).toHaveCSS("color", theme === "dark" ? "rgb(236, 237, 232)" : "rgb(27, 26, 23)");
    const override = await page.addStyleTag({ content: ":root { --ghrah-ui-color-text: #49596b }" });
    await expect(surface).toHaveCSS("color", "rgb(73, 89, 107)");
    await override.evaluate((element) => element.remove());
    await page.locator(".tc-toggle").click();
    for (const [width, scale] of [
      [1600, 100],
      [1600, 110],
      [1024, 100],
      [1024, 110],
      [390, 110],
    ] as const) {
      await page.setViewportSize({ width, height: 700 });
      await page.evaluate((percent) => {
        document.documentElement.style.fontSize = `${percent}%`;
      }, scale);
      expect(
        await page
          .locator(".turn-card")
          .evaluate((control) => control.scrollWidth),
      ).toBeLessThanOrEqual(width);
      const rail = await page.locator(".tc-avatar").boundingBox();
      expect(rail?.width).toBeCloseTo(
        ((width <= 760 ? 32 : 40) * scale) / 100,
        0,
      );
      const dot = await page
        .locator(".node--read .node-dot")
        .evaluate((node) => getComputedStyle(node).backgroundColor);
      expect(dot).toBe(
        theme === "dark" ? "rgb(143, 183, 156)" : "rgb(46, 125, 98)",
      );
    }
  });
}
