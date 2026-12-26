import { expect, test, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { stripTypeScriptTypes } from "node:module";
import { join } from "node:path";
import type { PublishedNode } from "../src/directory.ts";
import { root } from "./observer-runtime.ts";

const epoch = "a".repeat(32);
const probe = { component: "probe", publication: "2".repeat(32),
  id: "probe", owner: "one", slot: "main", module: "/components/probe/demo.js" };
const other = { component: "other", publication: "1".repeat(32),
  id: "other", owner: "two", slot: "main", module: "/components/other/demo.js" };

async function open(page: Page, source: string, failOnce = false) {
  // 只替换事件源与构件发布。壳、Vue 和模块加载器使用实际构建产物。
  await page.addInitScript(() => {
    class Events {
      onmessage?: (event: MessageEvent) => void;
      onerror?: () => void;
      constructor(readonly url: string) { Object.assign(window, { events: this }); }
      close() {}
    }
    Object.assign(window, { EventSource: Events });
  });
  const loads: string[] = [];
  await page.route("**/*", route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path === other.module) return route.fulfill({
      contentType: "text/javascript",
      body: 'import {h} from "/shell/vue.js"; export default {render(){return h("input")}}',
    });
    if (path === probe.module) {
      loads.push(url.search);
      if (failOnce && loads.length === 1) return route.fulfill({ status: 404 });
      return route.fulfill({ contentType: "text/javascript", body: source });
    }
    if (path === "/shell/style.css") return route.fulfill({ path: join(root, "ghrah-observer-web/dist/style.css") });
    if (path === "/shell/theme.css") return route.fulfill({ path: join(root, "ghrah-web-style/dist/theme.css") });
    if (path === "/" || path === "/shell/app.js" || path === "/shell/vue.js") {
      return route.fulfill({ path: join(root, "ghrah-observer-web/dist",
        path === "/" ? "index.html" : path.slice("/shell/".length)) });
    }
    return route.abort();
  });
  await page.goto("http://observer.test/");
  expect(await page.evaluate(() => (window as Window & { events: EventSource }).events.url))
    .toBe("http://observer.test/observer/events");
  return loads;
}

function publish(page: Page, nodes: PublishedNode[], revision = 1, reconnect = false) {
  return send(page, { schema: 1, epoch, revision, nodes }, reconnect);
}

test("重连时即使构件的监听器抛错，空目录仍能撤回旧根", async ({ page }) => {
  await open(page, `import {onUnmounted} from "/shell/vue.js";
  export default { props:["host"], setup({host}) {
    let reconnecting = false;
    onUnmounted(host.connection.subscribe(state => {
      if (state === "reconnecting") reconnecting = true;
      if (reconnecting && state === "connected") throw Error("listener");
    }));
    return () => "ACTIVE";
  }}`);
  await publish(page, [probe]);
  await expect(page.getByText("ACTIVE")).toBeVisible();
  await publish(page, [], 2, true);
  await expect(page.locator("main")).toBeEmpty();
  await publish(page, [other], 3);
  await expect(page.getByRole("textbox")).toBeVisible();
});

test("根模块下载失败可单独重试，保留其他构件的草稿", async ({ page }) => {
  const loads = await open(page, 'export default {render(){return "READY"}}', true);
  await publish(page, [probe, other]);
  await expect(page.getByRole("alert")).toContainText("probe");
  await page.getByRole("textbox").fill("草稿");
  await page.getByRole("button", { name: "重试" }).click();
  await expect(page.getByText("READY")).toBeVisible();
  await expect(page.getByRole("textbox")).toHaveValue("草稿");
  expect(loads).toEqual(["", "?retry=1"]);
});

test("重试期间撤回根构件，迟到的加载结果不能重新挂载", async ({ page }) => {
  await open(page, 'export default {render(){return "OLD"}}', true);
  await publish(page, [probe, other]);
  const retry = page.getByRole("button", { name: "重试" });
  await expect(retry).toBeVisible();
  const started = Promise.withResolvers<void>();
  const resume = Promise.withResolvers<void>();
  await page.route("**/demo.js?retry=*", async route => {
    started.resolve();
    await resume.promise;
    await route.fulfill({
      contentType: "text/javascript",
      body: 'window.loaded=true; export default {render(){return "OLD"}}',
    });
  });
  await retry.click();
  await started.promise;
  try {
    await publish(page, [other], 2);
    await expect(page.getByRole("status")).toHaveCount(0);
  } finally {
    resume.resolve();
  }
  await page.waitForFunction(() => "loaded" in window);
  await expect(page.getByRole("textbox")).toBeVisible();
  await expect(page.getByText("OLD")).toHaveCount(0);
});

test("子槽渲染错误只重建故障视图，不重载代码或重置父构件", async ({ page }) => {
  const loads = await open(page, `let failed = false;
    export default {render(){if (!failed) {failed=true; throw Error("render")} return "READY"}}`);
  const parent = { ...other, module: "/components/other/parent.js" };
  await page.route("**/parent.js", route => route.fulfill({
    contentType: "text/javascript",
    body: `import {h} from "/shell/vue.js";
      export default {render(){return h("section",[h("input"),this.$slots.child()])}}`,
  }));
  await publish(page, [parent, { ...probe, slot: "child", parent: { id: parent.id, owner: parent.owner } }]);
  await expect(page.getByRole("alert")).toContainText("probe");
  await page.getByRole("textbox").fill("父级状态");
  await page.getByRole("button", { name: "重试" }).click();
  await expect(page.getByText("READY")).toBeVisible();
  await expect(page.getByRole("textbox")).toHaveValue("父级状态");
  expect(loads).toEqual([""]);
});

async function send(page: Page, directory: unknown, reconnect = false) {
  await page.evaluate(({ directory, reconnect }) => {
    const { events } = window as Window & { events: EventSource };
    if (reconnect) events.onerror?.(new Event("error"));
    events.onmessage?.(new MessageEvent("message", { data: JSON.stringify(directory) }));
  }, { directory, reconnect });
}

const parentNode = { ...other, module: "/components/other/parent.js" };
const child = { ...probe, slot: "child",
  parent: { id: parentNode.id, owner: parentNode.owner } };

async function parentModule(page: Page) {
  await page.route("**/parent.js", route => route.fulfill({
    contentType: "text/javascript",
    body: `import {h} from "/shell/vue.js";
      export default {render(){return h("section",[h("input",{id:"parent"}),this.$slots.child?.()])}}`,
  }));
}

test("同发布重连不丢草稿，合并换代只重建对应子树，进程重启允许低修订", async ({ page }) => {
  const loads = await open(page, `import {h} from "/shell/vue.js";
    export default {render(){return h("input",{id:"child"})}}`);
  await parentModule(page);
  const first = { schema: 1, revision: 7, epoch, nodes: [parentNode, child] };
  await send(page, first);
  const parentInput = page.locator("#parent");
  const childInput = page.locator("#child");
  await parentInput.fill("parent");
  await childInput.fill("child");
  await send(page, first, true);
  await expect(childInput).toHaveValue("child");
  const replaced = { ...child, publication: "3".repeat(32) };
  await send(page, { ...first, revision: 9, nodes: [parentNode, replaced] });
  await expect(childInput).toHaveValue("");
  await expect(parentInput).toHaveValue("parent");
  await childInput.fill("new child");
  const next = { ...first, revision: 11, nodes: [{ ...parentNode, publication: "4".repeat(32) }, replaced] };
  await send(page, next);
  await expect(childInput).toHaveValue("");
  await expect(parentInput).toHaveValue("");
  await parentInput.fill("still here");
  await send(page, { schema: 1, nodes: [] });
  await expect(page.getByRole("alert")).toContainText("目录无效");
  await expect(parentInput).toHaveValue("still here");
  await send(page, { ...next, epoch: "b".repeat(32), revision: 1 }, true);
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(parentInput).toHaveValue("");
  expect(loads).toEqual([""]);
});

test("拒绝旧简版目录，键盘重连后只接受完整目录，错误版本不重置视图", async ({ page }) => {
  await open(page, "");
  await send(page, { schema: 1, nodes: [] });
  const retry = page.getByRole("button", { name: "重试" });
  await retry.focus();
  await retry.press("Enter");
  await publish(page, [other]);
  await page.getByRole("textbox").fill("草稿");
  await send(page, { schema: 2, epoch, revision: 2, nodes: [] });
  await expect(page.getByRole("alert")).toContainText("目录无效");
  await expect(page.getByRole("textbox")).toHaveValue("草稿");
  await publish(page, [other], 2);
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(page.getByRole("textbox")).toHaveValue("草稿");
});

test("子模块 404 可键盘重试，父级和其他根保留草稿", async ({ page }) => {
  await open(page, 'export default {render(){return "READY"}}', true);
  await parentModule(page);
  const sibling = { ...other, id: "sibling", component: "sibling", publication: "3".repeat(32),
    module: "/components/sibling/sibling.js" };
  await page.route("**/sibling.js", route => route.fulfill({ contentType: "text/javascript",
    body: 'import {h} from "/shell/vue.js"; export default {render(){return h("input",{id:"sibling"})}}' }));
  await send(page, { schema: 1, epoch, revision: 1, nodes: [parentNode, child, sibling] });
  await expect(page.getByRole("alert")).toContainText("probe");
  await page.locator("#parent").fill("父");
  await page.locator("#sibling").fill("兄弟");
  await page.getByRole("button", { name: "重试" }).press("Enter");
  await expect(page.getByText("READY")).toBeVisible();
  await expect(page.locator("#parent")).toHaveValue("父");
  await expect(page.locator("#sibling")).toHaveValue("兄弟");
});

test("公共状态使用主题的错误色与焦点色，明暗切换后仍可键盘重试", async ({ page }) => {
  await open(page, 'export default {render(){return "READY"}}', true);
  await publish(page, [probe]);
  const error = page.getByRole("alert");
  const retry = page.getByRole("button", { name: "重试" });
  await expect(error).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(retry).toBeFocused();
  const colors = new Set<string>();
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    const color = await error.evaluate(el => getComputedStyle(el).color);
    colors.add(color);
    await expect(retry).toHaveCSS("outline-style", "solid");
  }
  expect(colors.size).toBe(2);
  await page.locator("html").evaluate(el => {
    el.style.setProperty("--ghrah-ui-color-danger", "rgb(124, 20, 30)");
    el.style.setProperty("--ghrah-ui-color-focus", "rgb(31, 41, 51)");
  });
  await expect(error).toHaveCSS("color", "rgb(124, 20, 30)");
  await expect(retry).toHaveCSS("outline-color", "rgb(31, 41, 51)");
  await page.keyboard.press("Enter");
  await expect(page.getByText("READY")).toBeVisible();
});

test("最小应用与旧构件共存，无借用能力时只读，撤回后恢复空目录", async ({ page }) => {
  const sample = join(root, "contracts/observer/sample");
  const { configuration } = JSON.parse(await readFile(join(sample, "publication.json"), "utf8"));
  const { component, node, module } = configuration.observer_publication.descriptor;
  expect(probe).toMatchObject({ component, id: node, module: `/components/${component}/${module}` });
  const source = process.env.OBSERVER_SAMPLE_JS
    ? await readFile(process.env.OBSERVER_SAMPLE_JS, "utf8")
    : stripTypeScriptTypes(await readFile(join(sample, "demo.ts"), "utf8"));
  const loads = await open(page, source);
  await publish(page, []);
  await expect(page.locator("main")).toBeEmpty();
  expect(loads).toEqual([]);
  await publish(page, [probe, other], 2);
  await expect(page.getByText("只读预览")).toBeVisible();
  await expect(page.getByRole("textbox")).toBeVisible();
  await publish(page, [], 3);
  await expect(page.locator("main")).toBeEmpty();
});

test("应用未提供有效默认导出时，旧构件仍能使用", async ({ page }) => {
  await open(page, "export default 42");
  await publish(page, [probe, other]);
  await expect(page.getByRole("alert")).toContainText("无法加载 probe");
  await page.getByRole("textbox").fill("保留草稿");
  await publish(page, [other], 2);
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(page.getByRole("textbox")).toHaveValue("保留草稿");
});
