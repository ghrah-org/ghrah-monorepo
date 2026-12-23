import { expect, test, type Page, type WebSocketRoute } from "@playwright/test";
import { ObserverClient } from "@ghrah/observer-core";
import {
  ActionNodeSchema,
  AgentSnapshotSchema,
  RoomInfoPayloadSchema,
  type RoomTranscriptView,
} from "@ghrah/protocol";

// Agent 由模板创建：模板身份来自 Subject 模板库，mock 内置一份同 id 的模板。
const MOCK_TEMPLATE_ID = "mock.template";
const MOCK_TEMPLATE_REVISION = "1";

test("Project recovery shows the failed agent and retries without switching projects", async ({
  page,
}) => {
  await page.addInitScript(() => localStorage.setItem("ghrah-locale", "en"));
  const requests: string[] = [];
  await page.route("**/api/v1/projects/*/focus", async (route) => {
    requests.push(route.request().url());
    if (requests.length > 1) return route.continue();
    await route.fulfill({
      status: 503,
      json: { error: { code: "recovery_failed", message: "Cutter: snapshot missing" } },
    });
  });
  await page.goto("/");
  await page.locator(".project-item", { hasText: "demo-project" }).click();
  const alert = page.getByRole("alert").filter({ hasText: "Cutter: snapshot missing" });
  await expect(alert).toContainText("demo-project");
  await alert.getByRole("button", { name: "Retry recovery" }).click();
  await expect.poll(() => requests.length).toBe(2);
  expect(requests[1]).toBe(requests[0]);
  await expect(alert).toHaveCount(0);
});

test("Room aborts the selected turn and opens its persisted recovery branch", async ({ page }) => {
  let turnId: string | null = null;
  let droppedClosure = false;
  const commands: Array<{ type: string; payload: Record<string, unknown> }> = [];
  await page.routeWebSocket(
    (url) => url.hostname === "127.0.0.1" && url.port === "4113" && url.pathname === "/ws",
    (socket) => {
      const server = socket.connectToServer();
      socket.onMessage((message) => {
        commands.push(JSON.parse(message.toString()));
        server.send(message);
      });
      server.onMessage((message) => {
        const wire = JSON.parse(message.toString());
        if (turnId && wire.payload?.turn_id === turnId) {
          if (wire.type === "turn_closed") {
            droppedClosure = true;
            return;
          }
          if (wire.type === "hitl_resolved") return;
        }
        if (turnId && ["branch_created", "branch_activated"].includes(wire.type)) return;
        socket.send(message);
      });
    },
  );
  await page.addInitScript(() => localStorage.setItem("ghrah-locale", "en"));
  await page.goto("/");
  await page.locator(".project-item", { hasText: "demo-project" }).click();
  await page.locator(".room-list-row", { hasText: "backend" }).click();
  const waiting = page.locator('.turn-card[data-status="waiting_hitl"]');
  await expect(waiting).toBeVisible();
  turnId = await waiting.getAttribute("data-turn-id");
  expect(turnId).toBeTruthy();
  const card = page.locator(`.turn-card[data-turn-id="${turnId}"]`);
  const abort = card.getByRole("button", { name: "Abort turn" });
  await abort.click();
  const dialog = page.getByRole("dialog", { name: "Abort this turn?" });
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(abort).toBeFocused();
  expect(commands.filter(({ type }) => type === "turn_abort")).toHaveLength(0);

  await abort.press("Enter");
  await expect(dialog).toContainText("Changes already made by this turn will remain.");
  await dialog.getByRole("button", { name: "Abort turn" }).click();
  await expect(card).toHaveAttribute("data-status", "aborted");
  await expect(card.locator(".tc-wait")).toHaveCount(0);
  expect(droppedClosure).toBe(true);
  expect(commands.filter(({ type }) => type === "turn_abort")).toMatchObject([
    { payload: { turn_id: turnId, session_id: expect.any(String) } },
  ]);

  const recovery = await card.locator(".tc-recovery code").textContent();
  const beforeOpeningRecovery = commands.length;
  await card.getByRole("button", { name: "View recovery branch" }).click();
  await expect(page.locator(".chain-branch-select")).toHaveValue(recovery!);
  expect(commands.slice(beforeOpeningRecovery)).toContainEqual(
    expect.objectContaining({
      type: "agent_entity",
      payload: expect.objectContaining({ operation: { type: "context.list_sessions" } }),
    }),
  );
  expect(
    commands.some(({ type }) => type === "branch_activate" || type === "session_activate"),
  ).toBe(false);
});

test("Room keeps live activity and identical sends reconciled through a lost ACK and reconnect", async ({
  page,
}) => {
  const socketUrl = "ws://127.0.0.1:4113/ws";
  const client = new ObserverClient(socketUrl);
  await client.connect();
  const projectName = `transcript-${crypto.randomUUID()}`;
  const result = await client.createProject(projectName, {
    projectRootLocator: "/mock/transcript",
  });
  const projectId = (result.data as { project: { project_id: string } }).project.project_id;
  try {
    const agent = AgentSnapshotSchema.parse(
      (
        await client.createAgentEntity({
          project_id: projectId,
          name: "transcript-worker",
          template_id: MOCK_TEMPLATE_ID,
          revision: 1,
          start: true,
        })
      ).data,
    );
    const agentId = agent.identity.agent_id;
    const created = await client.createRoom(projectId, "Transcript Room");
    const room = RoomInfoPayloadSchema.parse((created.data as { room: unknown }).room);
    const secondCreated = await client.createRoom(projectId, "Quiet Room");
    const secondRoom = RoomInfoPayloadSchema.parse((secondCreated.data as { room: unknown }).room);
    expect(
      (await client.joinRoom(room.room_id, agentId, "agent", "transcript-worker")).success,
    ).toBe(true);
    expect(
      (await client.joinRoom(secondRoom.room_id, agentId, "agent", "transcript-worker")).success,
    ).toBe(true);
    expect(
      (
        await client.roomSend(
          room.room_id,
          { message: "Archived final reply", ability: "end_task" },
          agentId,
          "agent",
        )
      ).success,
    ).toBe(true);

    let browserSocket: WebSocketRoute | undefined;
    let beforeReconnect: (() => Promise<void>) | undefined;
    let droppedResult = false;
    let sentActivity = false;
    const wsRoomSends: string[] = [];
    const wsHistoryCommands: string[] = [];
    await page.routeWebSocket(
      (url) => `${url.origin}${url.pathname}` === socketUrl,
      async (socket) => {
        const prepare = beforeReconnect;
        beforeReconnect = undefined;
        await prepare?.();
        const server = socket.connectToServer();
        browserSocket = socket;
        socket.onMessage((payload) => {
          if (payload.toString().includes('"type":"room_send"'))
            wsRoomSends.push(payload.toString());
          if (payload.toString().includes('"type":"room_get_log"'))
            wsHistoryCommands.push(payload.toString());
          server.send(payload);
        });
        server.onMessage((raw) => {
          const message = JSON.parse(raw.toString());
          if (
            message.type === "command_result" &&
            wsRoomSends.length &&
            message.payload?.request_id === JSON.parse(wsRoomSends[0]).request_id
          ) {
            droppedResult = true;
            return;
          }
          socket.send(raw);
          if (
            !sentActivity &&
            wsRoomSends.length &&
            message.type === "turn_opened" &&
            message.payload?.project_id === projectId &&
            message.payload?.agent_id === agentId
          ) {
            sentActivity = true;
            const { project_id, agent_id, agent_name, turn_id } = message.payload;
            socket.send(
              JSON.stringify({
                type: "context_usage_updated",
                timestamp: Date.now() / 1000,
                payload: { project_id, agent_id, agent_name, turn_id, phase: "pre_call" },
              }),
            );
          }
        });
      },
    );
    await page.addInitScript(() => localStorage.setItem("ghrah-locale", "en"));
    await page.goto("/");
    await page.locator(".project-item", { hasText: projectName }).click();
    const endpoint = `/rooms/${room.room_id}/transcript`;
    const tail = page.waitForResponse((response) =>
      new URL(response.url()).pathname.endsWith(endpoint),
    );
    await page.locator(".room-list-row", { hasText: room.name }).press("Enter");
    expect((await tail).status()).toBe(200);
    await expect(page.locator("[data-ability=end_task]")).toHaveText(/Archived final reply/);

    const composer = page.locator(".chat-composer");
    const policy = composer.getByRole("combobox", { name: "Delivery policy" });
    await policy.selectOption("inject");
    for (let count = 0; count < 2; count += 1) {
      await composer.locator("textarea").fill("same text twice");
      await composer.locator('button[type="submit"]').click();
    }
    await expect(
      page.locator(".turn-card .tc-phase-text", { hasText: /^Generating$/ }),
    ).toBeVisible();
    await expect(page.locator(".agent-activity")).toContainText("Generating");
    await page.locator(".room-list-row", { hasText: secondRoom.name }).press("Enter");
    await expect(page.locator(".agent-activity")).toHaveCount(0);
    await expect(page.locator(".turn-card")).toHaveCount(0);
    await page.locator(".room-list-row", { hasText: room.name }).press("Enter");
    await expect(
      page.locator("[class*=entry-human--]", { hasText: "same text twice" }),
    ).toHaveCount(2);
    await expect(page.locator("[data-pending=true]")).toHaveCount(0);
    expect(droppedResult).toBe(true);
    expect(wsRoomSends).toHaveLength(2);
    expect(wsRoomSends.map((payload) => JSON.parse(payload).payload.delivery_policy)).toEqual([
      "inject",
      "queue",
    ]);

    await page.locator('button[aria-controls="room-detail-drawer"]').click();
    const manual = page.waitForResponse((response) => {
      const url = new URL(response.url());
      return url.pathname.endsWith(endpoint) && url.searchParams.has("since_seq");
    });
    await page
      .locator("#room-detail-drawer")
      .getByRole("button", { name: "Refresh delivery status", exact: true })
      .click();
    expect((await manual).status()).toBe(200);

    beforeReconnect = async () => {
      const sent = await client.roomSend(
        room.room_id,
        { message: "Reply while disconnected" },
        agentId,
        "agent",
      );
      expect(sent.success).toBe(true);
    };
    const reloadedTail = page.waitForResponse((response) => {
      const url = new URL(response.url());
      return (
        url.pathname.endsWith(endpoint) &&
        url.searchParams.get("limit") === "50" &&
        !url.searchParams.has("before_seq") &&
        !url.searchParams.has("since_seq")
      );
    });
    expect(browserSocket).toBeDefined();
    await browserSocket!.close({ code: 1001, reason: "reconnect test" });
    expect((await reloadedTail).status()).toBe(200);
    await expect(page.getByText("Reply while disconnected", { exact: true })).toBeVisible();
    await expect(
      page.locator("[class*=entry-human--]", { hasText: "same text twice" }),
    ).toHaveCount(2);
    expect(wsHistoryCommands).toEqual([]);
  } finally {
    const current = await client.getProject(projectId);
    const project = (current.data as { project: { version: number } }).project;
    await client.deleteProject({ projectId, expectedVersion: project.version, cascadeRooms: true });
    await client.disconnect();
  }
});

test("mock: create entity, start, create Session, send message and read offline history", async ({
  page,
}) => {
  const client = new ObserverClient("ws://127.0.0.1:4113/ws");
  await client.connect();
  const projectName = `browser-flow-${crypto.randomUUID()}`;
  const result = await client.createProject(projectName, { projectRootLocator: "/mock/browser" });
  const projectId = (result.data as { project: { project_id: string } }).project.project_id;
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  try {
    await page.addInitScript(() => localStorage.setItem("ghrah-locale", "en"));
    await page.goto("/");
    await page.locator(".project-item", { hasText: projectName }).click();
    await page.locator(".project-fixed-nav .sidebar-row", { hasText: "Agent overview" }).click();
    await page.getByRole("button", { name: "Create agent entity", exact: true }).click();
    const createDialog = page.getByRole("dialog", { name: "Create agent entity", exact: true });
    await createDialog.getByLabel("Name", { exact: true }).fill("browser-worker");
    await createDialog.getByLabel("Agent template", { exact: true }).fill(MOCK_TEMPLATE_ID);
    await createDialog
      .getByLabel("Template revision", { exact: true })
      .fill(MOCK_TEMPLATE_REVISION);
    await createDialog.getByRole("button", { name: "Create agent entity", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Agent entity · browser-worker", exact: true });
    await expect(dialog.locator(".entity-facts")).toContainText("Offline");
    await dialog.getByRole("button", { name: "Start agent", exact: true }).click();
    await expect(dialog.locator(".entity-facts")).toContainText("Online");
    await dialog.getByRole("button", { name: "Sessions & history", exact: true }).click();
    await dialog.getByLabel("New session name", { exact: true }).fill("browser-session");
    await dialog
      .getByLabel("Session system prompt (optional)", { exact: true })
      .fill("Browser prompt");
    await dialog.getByRole("button", { name: "Create session", exact: true }).click();
    await expect(dialog.getByRole("combobox", { name: "Session", exact: true })).toContainText(
      "browser-session",
    );
    const entities = await client.listAgentEntities(projectId);
    const agentId = (entities.data as { agents: Array<{ identity: { agent_id: string } }> })
      .agents[0].identity.agent_id;
    const sent = await client.sendMessage(
      { projectId, agentId, agentName: "browser-worker" },
      "browser hello",
    );
    expect(sent.success).toBe(true);
    await dialog.getByRole("button", { name: "Messages", exact: true }).click();
    await expect(dialog).toContainText("browser hello");
    await expect(dialog).toContainText("Completed");
    await dialog.getByRole("button", { name: "Overview", exact: true }).click();
    await dialog.getByRole("button", { name: "Stop agent", exact: true }).click();
    await dialog.getByRole("button", { name: "Confirm operation", exact: true }).click();
    await expect(dialog.locator(".entity-facts")).toContainText("Offline");
    await dialog.getByRole("button", { name: "Sessions & history", exact: true }).click();
    await dialog.getByRole("button", { name: "Load history", exact: true }).click();
    await expect(dialog).toContainText("browser hello");
    await dialog.getByRole("button", { name: "Close", exact: true }).click();
    const snapshot = await client.agent(projectId, agentId).start();
    expect(snapshot.runtime.availability).toBe("online");
    const peerResult = await client.createAgentEntity({
      project_id: projectId,
      name: "browser-peer",
      template_id: MOCK_TEMPLATE_ID,
      revision: 1,
      start: true,
    });
    const peer = AgentSnapshotSchema.parse(peerResult.data);
    const communication = page.locator(".communication-panel");
    await communication.locator("summary").click();
    await communication.locator(".communication-link select").nth(0).selectOption(agentId);
    await communication
      .locator(".communication-link select")
      .nth(1)
      .selectOption(peer.identity.agent_id);
    await communication.locator("textarea").fill("browser A to B");
    await communication.getByRole("button", { name: "Run verification", exact: true }).click();
    await expect(communication).toContainText("[mock:browser-peer] browser A to B");
    await page
      .locator(".agents-overview-list li", { hasText: "browser-worker" })
      .getByRole("button", { name: "Open assembly", exact: true })
      .click();
    const assembly = page.locator(".assembly-detail");
    await expect(assembly).toContainText("Lifecycle: Running");
    await page.route(`**/agents/${agentId}/ability-package-groups`, async (route) => {
      const response = await route.fetch();
      const json = await response.json();
      const notes = json.groups.find(
        (group: { full_name: string }) => group.full_name === "demo.notes",
      );
      const version = notes.versions.find((row: { origin: string }) => row.origin === "installed");
      version.project.selected = true;
      version.grantable_operations = ["read_note"];
      version.path_operations = ["read_note"];
      version.default_allowed_roots = ["/mock/browser/notes"];
      await route.fulfill({ response, json });
    });
    await assembly.getByRole("tab", { name: "Grants", exact: true }).click();
    await assembly.getByRole("button", { name: "Add ability", exact: true }).click();
    const grantDialog = page.getByRole("dialog", { name: "Add ability", exact: true });
    await grantDialog.getByRole("radio", { name: "Notes", exact: true }).check();
    await expect(grantDialog).toContainText("/mock/browser/notes");
    for (const width of [1600, 1024]) {
      for (const scale of [1, 1.1]) {
        await page.setViewportSize({ width, height: 900 });
        await page.evaluate((value) => {
          document.documentElement.style.setProperty("--font-scale", String(value));
        }, scale);
        const bounds = await grantDialog.evaluate((element) => ({
          left: element.getBoundingClientRect().left,
          right: element.getBoundingClientRect().right,
          overflow: element.scrollWidth - element.clientWidth,
        }));
        expect(bounds.left).toBeGreaterThanOrEqual(0);
        expect(bounds.right).toBeLessThanOrEqual(width);
        expect(bounds.overflow).toBeLessThanOrEqual(1);
        await expect(
          grantDialog.getByRole("button", { name: "Save grant", exact: true }),
        ).toBeEnabled();
      }
    }
    await grantDialog.getByRole("button", { name: "Cancel", exact: true }).click();
    await page.setViewportSize({ width: 1600, height: 900 });
    await page.evaluate(() => document.documentElement.style.setProperty("--font-scale", "1"));
    await assembly.getByRole("checkbox", { name: "Available", exact: true }).uncheck();
    const savedGrant = page.waitForResponse(
      (response) =>
        response.request().method() === "PUT" &&
        response.url().endsWith("/ability-tree/grants/ghrah-fs"),
    );
    await assembly.getByRole("button", { name: "Save grant", exact: true }).click();
    expect((await savedGrant).status()).toBe(200);
    await assembly.getByRole("tab", { name: "Tools", exact: true }).click();
    const selectedTool = assembly.locator(".tool-selector input");
    const unbound = page.waitForResponse(
      (response) =>
        response.request().method() === "DELETE" &&
        response.url().includes("/ability-tree/tools/read_file"),
    );
    await selectedTool.click();
    const unbindDialog = page.getByRole("dialog", { name: "Unbind read_file?", exact: true });
    await expect(selectedTool).toBeChecked();
    await unbindDialog.getByRole("button", { name: "Confirm", exact: true }).click();
    expect((await unbound).status()).toBe(200);
    await expect(selectedTool).not.toBeChecked();
    const bound = page.waitForResponse(
      (response) =>
        response.request().method() === "PUT" &&
        response.url().endsWith("/ability-tree/tools/read_file"),
    );
    await selectedTool.check();
    expect((await bound).status()).toBe(200);
    await expect(assembly.locator(".respawn-banner")).toContainText(
      "These changes take effect after this agent restarts.",
    );
    await client.agent(projectId, agentId).stop();
    const afterRestart = await client.agent(projectId, agentId).start();
    await assembly.getByRole("tab", { name: "Overview", exact: true }).click();
    await expect(assembly).toContainText(afterRestart.runtime.incarnation_id!);
    await expect(assembly.locator(".respawn-banner")).not.toContainText(
      "These changes take effect after this agent restarts.",
    );
    await assembly.getByRole("tab", { name: "Changes", exact: true }).click();
    await expect(assembly).toContainText("Reason Bind tool");
    await assembly.getByRole("tab", { name: "Versions", exact: true }).click();
    await expect(assembly).toContainText("Filesystem");
    expect(pageErrors).toEqual([]);
  } finally {
    const current = await client.getProject(projectId);
    const project = (current.data as { project: { version: number } }).project;
    await client.deleteProject({ projectId, expectedVersion: project.version, cascadeRooms: true });
    await client.disconnect();
  }
});

function firstVisible(page: Page) {
  return page.locator(".chat-conversation").evaluate((el) => {
    const { top, bottom } = el.getBoundingClientRect();
    const rows = el.querySelectorAll<HTMLElement>(
      "[data-room-item][data-entry-id], [data-room-item][data-turn-id]",
    );
    for (const row of rows) {
      const rect = row.getBoundingClientRect();
      if (rect.bottom > top && rect.top < bottom) {
        return { id: row.dataset.entryId ?? row.dataset.turnId, offset: rect.top - top };
      }
    }
    return null;
  });
}

function entryOffset(page: Page, id: string) {
  return page.locator(".chat-conversation").evaluate((el, entryId) => {
    const row = el.querySelector<HTMLElement>(`[data-entry-id="${CSS.escape(entryId)}"]`);
    return row ? row.getBoundingClientRect().top - el.getBoundingClientRect().top : null;
  }, id);
}

test("archives older Room messages and reloads them on request", async ({ page }) => {
  const client = new ObserverClient("ws://127.0.0.1:4113/ws");
  await client.connect();
  const projectName = `archive-${crypto.randomUUID()}`;
  const created = await client.createProject(projectName, {
    projectRootLocator: "/mock/history-archive",
  });
  const projectId = (created.data as { project: { project_id: string } }).project.project_id;
  try {
    const createdRoom = await client.createRoom(projectId, "Archive Room");
    const room = RoomInfoPayloadSchema.parse((createdRoom.data as { room: unknown }).room);
    for (let index = 1; index <= 14; index++) {
      expect(
        (await client.roomSend(room.room_id, { message: `Archive message ${index}` })).success,
      ).toBe(true);
    }
    await page.addInitScript(() => localStorage.setItem("ghrah-locale", "en"));
    await page.goto("/");
    await page.locator(".project-item", { hasText: projectName }).click();
    await page.locator(".room-list-row", { hasText: room.name }).press("Enter");
    const pane = page.locator(".chat-conversation");
    const old = pane.getByText("Archive message 1", { exact: true });
    await expect(old).toBeAttached();
    await page.getByRole("button", { name: "Archive older messages" }).click();
    await expect(page.getByText("Older history archived.")).toBeVisible();
    await expect(old).toHaveCount(0);
    await expect(pane.getByText("Archive message 5", { exact: true })).toBeAttached();
    await pane.evaluate((element) => (element.scrollTop = 0));
    const more = pane.getByRole("button", { name: "Load more archived messages" });
    await more.click();
    await expect(old).toBeVisible();
    await page.reload();
    await page.locator(".project-item", { hasText: projectName }).click();
    await page.locator(".room-list-row", { hasText: room.name }).press("Enter");
    await expect(more).toBeVisible();
    await expect(old).toHaveCount(0);
  } finally {
    const current = await client.getProject(projectId);
    const project = (current.data as { project: { version: number } }).project;
    await client.deleteProject({ projectId, expectedVersion: project.version, cascadeRooms: true });
    await client.disconnect();
  }
});

test("restores the history viewport after switching tabs and reconnecting across a gap", async ({
  page,
}) => {
  const socketUrl = "ws://127.0.0.1:4113/ws";
  const client = new ObserverClient(socketUrl);
  await client.connect();
  const name = `history-recovery-${crypto.randomUUID()}`;
  const created = await client.createProject(name, {
    projectRootLocator: "/mock/history-recovery",
  });
  const projectId = (created.data as { project: { project_id: string } }).project.project_id;
  let browserSocket: WebSocketRoute | undefined;
  let beforeReconnect: (() => Promise<void>) | undefined;
  try {
    const createdRoom = await client.createRoom(projectId, "History window");
    const room = RoomInfoPayloadSchema.parse((createdRoom.data as { room: unknown }).room);
    expect((await client.createRoom(projectId, "Other history tab")).success).toBe(true);
    const endpoint = `/api/v1/projects/${projectId}/rooms/${room.room_id}/transcript`;
    const send = async (first: number, last: number) => {
      const messages = await Promise.all(
        Array.from({ length: last - first + 1 }, (_, index) =>
          client.roomSend(room.room_id, { message: `Window message ${first + index}` }),
        ),
      );
      expect(messages.every(({ success }) => success)).toBe(true);
    };
    await send(1, 170);
    await page.routeWebSocket(
      (url) => `${url.origin}${url.pathname}` === socketUrl,
      async (socket) => {
        const prepare = beforeReconnect;
        beforeReconnect = undefined;
        await prepare?.();
        socket.connectToServer();
        browserSocket = socket;
      },
    );
    const historyReads: number[] = [];
    page.on("request", (request) => {
      const url = new URL(request.url());
      if (url.pathname === endpoint && url.searchParams.has("before_seq"))
        historyReads.push(Number(url.searchParams.get("before_seq")));
    });
    await page.addInitScript(() => localStorage.setItem("ghrah-locale", "en"));
    await page.goto("/");
    await page.locator(".project-item", { hasText: name }).click();
    await page.locator(".room-list-row", { hasText: "History window" }).press("Enter");
    const pane = page.locator(".chat-conversation");
    const entries = pane.locator("[data-room-item][data-entry-id]");
    await expect(entries).toHaveCount(50);
    await expect
      .poll(() => pane.evaluate((el) => el.scrollHeight - el.clientHeight - el.scrollTop))
      .toBeLessThan(2);
    await pane.evaluate((el) => {
      el.scrollTop = 24;
    });
    await expect(entries).toHaveCount(100);

    const anchorMessage = pane.getByText("Window message 92", { exact: true });
    const focusHistory = () =>
      anchorMessage.evaluate((node) => {
        const pane = node.closest<HTMLElement>(".chat-conversation")!;
        const row = node.closest<HTMLElement>("[data-room-item]")!;
        pane.scrollTop += row.getBoundingClientRect().top - pane.getBoundingClientRect().top + 5;
      });
    await focusHistory();
    await expect.poll(async () => (await firstVisible(page))?.offset).toBeLessThan(0);
    const anchor = (await firstVisible(page))!;
    expect(anchor.id).toBeTruthy();
    const expectAnchor = async () => {
      await expect
        .poll(async () => {
          const offset = await entryOffset(page, anchor.id!);
          return offset === null ? Infinity : Math.abs(offset - anchor.offset);
        })
        .toBeLessThanOrEqual(2);
    };
    await page.locator(".room-list-row", { hasText: "Other history tab" }).press("Enter");
    await expect(page.getByRole("heading", { name: "Other history tab" })).toBeVisible();
    await page.getByRole("tab", { name: "History window" }).click();
    await expectAnchor();

    beforeReconnect = () => send(171, 260);
    await browserSocket!.close({ code: 1001, reason: "restore reading window" });
    const fill = pane.getByRole("button", { name: "Load messages between these pages" });
    await expect(fill).toBeAttached();
    await expectAnchor();
    await expect(pane.getByText("Window message 260", { exact: true })).toBeAttached();
    expect(historyReads.at(-1)).toBeLessThan(121);
    await fill.click();
    await expect(pane.getByText("Window message 180", { exact: true })).toBeAttached();

    await focusHistory();
    await expectAnchor();
    await page.route(
      (url) => url.pathname === endpoint && url.searchParams.has("before_seq"),
      async (route) => {
        const response = await route.fetch();
        const snapshot = (await response.json()) as RoomTranscriptView;
        await route.fulfill({
          response,
          json: {
            ...snapshot,
            entries: snapshot.entries.filter((entry) => entry.entry_id !== anchor.id),
          },
        });
      },
    );
    await browserSocket!.close({ code: 1001, reason: "restore a nearby message" });
    const fallbackNotice = page.getByText(
      "The original message is no longer available. Showing nearby history.",
    );
    await expect(fallbackNotice).toBeVisible();
    await expect(anchorMessage).toHaveCount(0);
    await expect(pane.getByText("Window message 93", { exact: true })).toBeInViewport();

    await pane.evaluate((el) => {
      el.scrollTop = el.scrollHeight;
    });
    await expect
      .poll(() => pane.evaluate((el) => el.scrollHeight - el.clientHeight - el.scrollTop))
      .toBeLessThan(2);
    // 等滚动事件已同步阅读状态，再断开连接。
    await expect(fallbackNotice).toHaveCount(0);
    beforeReconnect = () => send(261, 261);
    await browserSocket!.close({ code: 1001, reason: "restore live tail" });
    await expect(pane.getByText("Window message 261", { exact: true })).toBeVisible();
    await expect(entries).toHaveCount(50);
    await expect(fill).toHaveCount(0);

    await page.reload();
    await page.locator(".project-item", { hasText: name }).click();
    await page.locator(".room-list-row", { hasText: "History window" }).press("Enter");
    await expect(pane.getByText("Window message 261", { exact: true })).toBeInViewport();
    await expect(entries).toHaveCount(50);
  } finally {
    const current = await client.getProject(projectId);
    const project = (current.data as { project: { version: number } }).project;
    await client.deleteProject({ projectId, expectedVersion: project.version, cascadeRooms: true });
    await client.disconnect();
  }
});

test("pages a long Room history without shifting the reader or losing new messages", async ({
  page,
}) => {
  const client = new ObserverClient("ws://127.0.0.1:4113/ws");
  await client.connect();
  const name = `long-history-${crypto.randomUUID()}`;
  const created = await client.createProject(name, { projectRootLocator: "/mock/long-history" });
  const projectId = (created.data as { project: { project_id: string } }).project.project_id;

  let releasePage!: () => void;
  const heldPage = new Promise<void>((resolve) => {
    releasePage = resolve;
  });

  try {
    const response = await client.createRoom(projectId, "Long history");
    const room = RoomInfoPayloadSchema.parse((response.data as { room: unknown }).room);
    const endpoint = `/api/v1/projects/${projectId}/rooms/${room.room_id}/transcript`;
    const send = async (start: number, last: number) => {
      for (let first = start; first <= last; first += 50) {
        const responses = await Promise.all(
          Array.from({ length: Math.min(50, last - first + 1) }, (_, offset) =>
            client.roomSend(room.room_id, { message: `History message ${first + offset}` }),
          ),
        );
        expect(responses.every(({ success }) => success)).toBe(true);
      }
    };
    await send(1, 925);
    const agent = AgentSnapshotSchema.parse(
      (
        await client.createAgentEntity({
          project_id: projectId,
          name: "history-worker",
          template_id: MOCK_TEMPLATE_ID,
          revision: 1,
          start: true,
        })
      ).data,
    );
    const { agent_id: agentId } = agent.identity;
    expect((await client.joinRoom(room.room_id, agentId, "agent", "history-worker")).success).toBe(
      true,
    );
    await send(926, 975);
    expect((await client.leaveRoom(room.room_id, agentId)).success).toBe(true);
    await send(976, 1000);
    await expect
      .poll(async () => {
        const response = await page.request.get(
          `http://127.0.0.1:4114${endpoint}?before_seq=976&limit=50`,
        );
        const history: RoomTranscriptView = await response.json();
        return history.turns.filter(({ status }) => status === "closed").length;
      })
      .toBe(50);

    const cursors: string[] = [];
    await page.route(
      (url) => url.pathname === endpoint,
      async (route) => {
        const before = new URL(route.request().url()).searchParams.get("before_seq");
        if (before === null) return route.continue();
        cursors.push(before);
        if (cursors.length === 1) return route.fulfill({ status: 503, body: "{}" });
        if (cursors.length === 2) await heldPage;
        return route.continue();
      },
    );
    await page.addInitScript(() => localStorage.setItem("ghrah-locale", "en"));
    await page.goto("/");
    await page.locator(".project-item", { hasText: name }).click();
    await page.locator(".room-list-row", { hasText: room.name }).press("Enter");
    const container = page.locator(".chat-conversation");
    const messages = container.locator("[data-room-item][data-entry-id]");
    await expect(messages).toHaveCount(50);
    await expect
      .poll(() => container.evaluate((el) => el.scrollHeight - el.clientHeight - el.scrollTop))
      .toBeLessThan(2);
    await container.evaluate((el) => {
      el.scrollTop = 24;
    });
    await expect(container.getByRole("alert")).toHaveText("Could not load earlier messages.");
    await expect(messages).toHaveCount(50);
    expect(cursors).toEqual(["951"]);

    await container.getByRole("button", { name: "Retry loading earlier messages" }).press("Enter");
    await expect(
      container.getByRole("button", { name: "Loading earlier messages…" }),
    ).toBeVisible();
    const anchor = await firstVisible(page);
    expect(anchor?.id).toBeTruthy();
    expect(
      (await client.roomSend(room.room_id, { message: "New message during history fetch" }))
        .success,
    ).toBe(true);
    releasePage();
    await expect(messages).toHaveCount(101);
    await expect(
      container.getByText("New message during history fetch", { exact: true }),
    ).toBeAttached();
    expect(cursors).toEqual(["951", "951"]);
    const restoredOffset = await container.evaluate((el, id) => {
      const row = [...el.querySelectorAll<HTMLElement>("[data-room-item]")].find(
        (item) => (item.dataset.entryId ?? item.dataset.turnId) === id,
      );
      return row ? row.getBoundingClientRect().top - el.getBoundingClientRect().top : null;
    }, anchor!.id);
    expect(restoredOffset).not.toBeNull();
    expect(Math.abs(restoredOffset! - anchor!.offset)).toBeLessThanOrEqual(2);

    const index = container.getByRole("combobox", { name: "Jump to turn" });
    await expect(index.locator("option")).toHaveCount(51);
    const firstTurn = await index.locator("option").nth(1).getAttribute("value");
    await index.press("ArrowDown");
    await expect(container.locator(`[data-turn-id="${firstTurn}"] .tc-toggle`)).toBeFocused();
    await expect(index).toHaveValue("");

    const card = container.locator(`[data-turn-id="${firstTurn}"]`);
    const turnUrl = `/api/v1/projects/${projectId}/agents/${agentId}/turns/${firstTurn}`;
    const detail = await (await page.request.get(`http://127.0.0.1:4114${turnUrl}`)).json();
    const nodes = Array.from({ length: 102 }, (_, i) =>
      ActionNodeSchema.parse({
        id: `long-node-${i}`,
        turn_id: firstTurn,
        agent_name: agentId,
        timestamp: "2026-12-02T00:00:00+00:00",
        metadata: i < 2 ? { node_kind: i === 0 ? "compact" : "incomplete" } : {},
      }),
    );
    const nodeRequests: (string | null)[] = [];
    await page.route(
      (url) => url.pathname === `${turnUrl}/nodes`,
      async (route) => {
        const before = new URL(route.request().url()).searchParams.get("before_node_id");
        nodeRequests.push(before);
        if (nodeRequests.length === 2) return route.fulfill({ status: 503, body: "{}" });
        const end = before ? nodes.findIndex((node) => node.id === before) : nodes.length;
        const start = Math.max(0, end - 50);
        return route.fulfill({
          json: {
            turn: {
              ...detail.turn,
              stats: { ...detail.turn.stats, node_count: nodes.length, steps: 100 },
            },
            nodes: nodes.slice(start, end),
            first_node_index: start,
            steps_before: Math.max(0, start - 2),
            next_before_node_id: start ? nodes[start].id : null,
          },
        });
      },
    );
    const renderedNodes = card.locator("[data-turn-node]");
    expect(nodeRequests).toEqual([]);
    await card.locator(".tc-toggle").press("Enter");
    await expect(renderedNodes).toHaveCount(50);
    expect(nodeRequests).toEqual([null]);
    const moreNodes = card.getByRole("button", { name: "Load earlier steps (50)" });
    await moreNodes.press("Enter");
    await expect(card.getByRole("alert")).toHaveText("Failed to load steps");
    await expect(renderedNodes).toHaveCount(50);

    const originalNode = card.locator('[data-turn-node="long-node-52"]');
    const originalTop = (await originalNode.boundingBox())!.y;
    await moreNodes.press("Enter");
    await expect(renderedNodes).toHaveCount(100);
    expect(Math.abs((await originalNode.boundingBox())!.y - originalTop)).toBeLessThanOrEqual(2);
    const earlierRecords = card.getByRole("button", { name: "Load earlier records" });
    await expect(earlierRecords).toBeFocused();
    await earlierRecords.press("Enter");
    await expect(renderedNodes).toHaveCount(102);
    await expect(card.locator("[data-turn-node]:focus")).toHaveCount(1);
    expect(nodeRequests).toEqual([null, "long-node-52", "long-node-52", "long-node-2"]);
    expect(
      await renderedNodes.evaluateAll(
        (rows) => new Set(rows.map((row) => row.getAttribute("data-turn-node"))).size,
      ),
    ).toBe(102);
  } finally {
    releasePage();
    const current = await client.getProject(projectId);
    const project = (current.data as { project: { version: number } }).project;
    await client.deleteProject({ projectId, expectedVersion: project.version, cascadeRooms: true });
    await client.disconnect();
  }
});
