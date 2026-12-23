import { expect, test, type Locator } from "@playwright/test";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { start, writeAgentconfManifest } from "./observer-runtime.ts";

test.use({ isMobile: true, hasTouch: true, viewport: { width: 360, height: 640 } });

// 滚动到控件会掩盖初始布局的裁切，直接检查可视范围和中心点的命中目标。
async function reachable(control: Locator) {
  await expect(control).toBeInViewport({ ratio: 1 });
  expect(await control.evaluate(element => {
    const box = element.getBoundingClientRect();
    return element.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
  })).toBe(true);
}

test("手机竖屏的普通页和桌面窗口都能阅读 Room 并操作输入栏", async ({ page, request }) => {
  const dir = await mkdtemp(join(tmpdir(), "ghrah-mobile-room-"));
  let runtime: Awaited<ReturnType<typeof start>> | undefined;
  try {
    const manifest = await writeAgentconfManifest(dir, join(dir, "agentconf.db"));
    runtime = await start(manifest, join(dir, "control.sock"));
    const { url } = runtime;
    async function post(path: string, data: object) {
      const response = await request.post(url + "/api/subject/" + path, { data });
      await expect(response).toBeOK();
      return response.json();
    }
    const { project_id } = await post("project/project-create", { request_id: "p", name: "手机项目" });
    const { room_id } = await post("project/room-create", { project_id, request_id: "r", name: "需求讨论" });
    const { template_id } = await post("agent-templates/create", {
      request_id: "t", config: { metadata: { namespace: "test", name: "writer" } },
    });
    const { agent_id } = await post("project/project-agent-create", {
      project_id, request_id: "a", name: "项目协作者", template_id, template_revision: 1, abilities: [],
    });
    await post("project/room-member-add", { project_id, room_id, agent_id, expected_revision: 0 });

    for (const route of ["", "/desktop"]) {
      await page.setViewportSize({ width: 360, height: 640 });
      await page.goto(url + route);
      if (route) {
        await page.getByRole("navigation", { name: "Dock" }).getByRole("button", { name: "Subject" }).tap();
      }
      await page.getByRole("button", { name: "手机项目", exact: true }).tap();
      await page.locator(".room-list-row").filter({ hasText: "需求讨论" }).tap();
      const room = page.getByRole("region", { name: "Project Room 聊天" });
      const editor = room.getByLabel("消息", { exact: true });
      const send = room.getByRole("button", { name: "发送", exact: true });
      await room.getByLabel("收件 Agent").selectOption(agent_id);
      await editor.tap();
      await editor.fill("竖屏草稿");
      await expect(send).toBeEnabled();
      for (const [width, height] of [[320, 568], [360, 640], [390, 844], [430, 932]]) {
        await page.setViewportSize({ width, height });
        expect(await page.locator(".subject-project").evaluate(e => e.scrollWidth)).toBe(width);
        const history = room.getByRole("region", { name: "聊天记录" });
        expect((await history.boundingBox())!.height).toBeGreaterThanOrEqual(48);
        await reachable(history);
        await reachable(editor);
        await reachable(room.getByLabel("收件 Agent"));
        await reachable(room.getByLabel("目标分支"));
        await reachable(send);
      }
      // 缩短视口只验证布局回退，不模拟具体系统的软键盘行为。
      await page.setViewportSize({ width: 390, height: 420 });
      await editor.fill("多行草稿\n".repeat(20));
      await send.scrollIntoViewIfNeeded();
      await reachable(send);
      await page.setViewportSize({ width: 390, height: 844 });
      await page.getByRole("button", { name: "需求讨论 的操作" }).tap();
      await page.getByRole("button", { name: "管理 Room" }).tap();
      await page.getByRole("button", { name: "关闭 Room 详情" }).tap();
      await expect(editor).toHaveValue("多行草稿\n".repeat(20));
    }
  } finally {
    await runtime?.stop();
    await rm(dir, { recursive: true, force: true });
  }
});
