// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { ObserverClient } from "@ghrah/observer-core";
import { AgentSnapshotSchema } from "@ghrah/protocol";
import { expect, test } from "@playwright/test";

test("a fresh Observer opens persisted action history without starting the Agent", async ({
  page,
}) => {
  const client = new ObserverClient("ws://127.0.0.1:4113/ws");
  await client.connect();
  const projectName = `offline-chain-${crypto.randomUUID()}`;
  const result = await client.createProject(projectName, { projectRootLocator: "/mock/offline" });
  expect(result.success).toBe(true);
  const projectId = (result.data as { project: { project_id: string } }).project.project_id;
  try {
    const agentName = "offline-worker";
    const snapshot = AgentSnapshotSchema.parse(
      (
        await client.createAgentEntity({
          project_id: projectId,
          name: agentName,
          template_id: "mock.template",
          revision: 1,
          start: true,
        })
      ).data,
    );
    const agentId = snapshot.identity.agent_id;
    const target = { projectId, agentId, agentName };
    const entity = client.agent(projectId, agentId);
    expect((await client.sendMessage(target, "persisted offline history")).success).toBe(true);
    await entity.stop();

    const calls: Array<{ type: string; payload: Record<string, unknown> }> = [];
    await page.routeWebSocket(
      (url) => url.port === "4113" && url.pathname === "/ws",
      (socket) => {
        const server = socket.connectToServer();
        socket.onMessage((message) => {
          calls.push(JSON.parse(message.toString()));
          server.send(message);
        });
      },
    );
    await page.addInitScript(() => localStorage.setItem("ghrah-locale", "en"));
    await page.goto("/");
    await page.locator(".project-item", { hasText: projectName }).click();
    await page.locator(".project-fixed-nav .sidebar-row", { hasText: "Agent overview" }).click();
    const row = page.locator(".agents-overview-list li", { hasText: agentName });
    await expect(row).toContainText("Stopped");
    expect(calls.some(({ type }) => type === "get_chain_history")).toBe(false);
    await row.getByRole("button", { name: new RegExp(agentName) }).click();

    const canvas = page.locator(".ac-canvas-svg");
    const node = canvas.getByRole("button").filter({ has: page.locator(".ac-node-badge--head") });
    await expect(node).toBeAttached();
    await node.click();
    await expect(node).toHaveAttribute("aria-pressed", "true");
    await expect(page.locator(".ac-detail-wrap")).toContainText("conversation");
    expect(
      calls.some(
        ({ type, payload }) =>
          type === "agent_entity" &&
          payload.agent_id === agentId &&
          (payload.operation as { type: string }).type === "context.list_sessions",
      ),
    ).toBe(true);
    expect(
      calls.some(
        ({ type, payload }) => type === "get_chain_history" && payload.agent_id === agentId,
      ),
    ).toBe(true);
    expect((await entity.snapshot()).runtime.availability).toBe("offline");
    expect(
      calls.some(
        ({ type, payload }) =>
          type === "spawn_agent" ||
          (type === "agent_entity" && (payload.operation as { type: string }).type === "start"),
      ),
    ).toBe(false);
  } finally {
    await client.disconnect();
  }
});
