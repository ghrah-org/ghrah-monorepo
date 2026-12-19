import { expect, test, type Page } from "@playwright/test";
import { join } from "node:path";
import type { DirectoryNode } from "../src/directory.ts";
import { root } from "./observer-runtime.ts";

const probe = { id: "probe", owner: "one", slot: "main", module: "/components/probe/demo.js" };
const other = { id: "other", owner: "two", slot: "main", module: "/components/other/demo.js" };

async function open(page: Page, source: string, failOnce = false) {
  // 只替换事件源与构件发布。壳、Vue 和模块加载器使用实际构建产物。
  await page.addInitScript(() => {
    class Events {
      onmessage?: (event: MessageEvent) => void;
      onerror?: () => void;
      constructor() { Object.assign(window, { events: this }); }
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
    if (path.endsWith(".css")) return route.fulfill({ contentType: "text/css", body: "" });
    if (path === "/" || path === "/shell/app.js" || path === "/shell/vue.js") {
      return route.fulfill({ path: join(root, "ghrah-observer-web/dist",
        path === "/" ? "index.html" : path.slice("/shell/".length)) });
    }
    return route.abort();
  });
  await page.goto("http://observer.test/");
  return loads;
}

function publish(page: Page, nodes: DirectoryNode[], reconnect = false) {
  return page.evaluate(({ nodes, reconnect }) => {
    const { events } = window as Window & { events: EventSource };
    if (reconnect) events.onerror?.(new Event("error"));
    events.onmessage?.(new MessageEvent("message", { data: JSON.stringify({ schema: 1, nodes }) }));
  }, { nodes, reconnect });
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
  await publish(page, [], true);
  await expect(page.locator("main")).toBeEmpty();
  await publish(page, [other]);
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
    await publish(page, [other]);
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
