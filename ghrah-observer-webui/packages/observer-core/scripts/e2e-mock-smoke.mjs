#!/usr/bin/env node

// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 端到端 Mock 冒烟：通过 ObserverClient、connectStores 和 TurnApiClient
 * 使用 @ghrah/mock-server 的 demo 场景，验证 WS 命令、事件与 REST 历史读取。
 *
 * 用法（在 ghrah-observer-webui 目录执行）：
 *   pnpm build:deps      # 构建 protocol / plugin-registry / observer-core / mock-server 的 dist
 *   node packages/observer-core/scripts/e2e-mock-smoke.mjs
 */
import { setTimeout as delay } from "node:timers/promises";
import { createPinia, setActivePinia } from "pinia";

import {
  createMockHttpServer,
  demoScenario,
  MockServer,
  MockState,
  runScenario,
} from "../../mock-server/dist/index.js";
import { AgentSnapshotSchema, CommandType, EventType } from "../../protocol/dist/index.js";
import {
  connectStores,
  createTranscriptReader,
  ObserverClient,
  createAbilityControlClient,
  HttpClient,
  TurnApiClient,
  useActionChainsStore,
  useAgentsStore,
  useBranchesStore,
  useChatStore,
  useHitlStore,
  useProjectsStore,
  useRoomsStore,
  useSessionsStore,
  useTranscriptStore,
} from "../dist/index.js";

let failures = 0;
function check(label, cond) {
  if (cond) {
    console.log(`  PASS ${label}`);
  } else {
    failures += 1;
    console.error(`  FAIL ${label}`);
  }
}

async function waitFor(label, cond, timeoutMs = 20_000, intervalMs = 100) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (cond()) return true;
    await delay(intervalMs);
  }
  console.error(`  TIMEOUT waiting: ${label}`);
  return false;
}

async function main() {
  // ── 1. 起 mock server（随机端口）+ demo 场景回放 ──
  const state = new MockState({ simulateChains: true, hitlTimeoutMs: 30_000 });
  const server = new MockServer({ port: 0, state, logger: () => {} });
  await server.start();
  const cancelScenario = runScenario(demoScenario, {
    state,
    apply: (type, payload) => state.handleCommand(type, payload),
  });
  console.log(`mock server on ws://localhost:${server.port}/ws (scenario: demo)`);

  // ── 2. 真实 ObserverClient + connectStores ──
  setActivePinia(createPinia());
  const projects = useProjectsStore();
  const rooms = useRoomsStore();
  const agents = useAgentsStore();
  const chains = useActionChainsStore();
  const sessions = useSessionsStore();
  const branches = useBranchesStore();
  const hitl = useHitlStore();
  const chat = useChatStore();

  const client = new ObserverClient(`ws://localhost:${server.port}/ws`);
  const http = createMockHttpServer({ port: 0, state });
  await http.start();
  const httpClient = new HttpClient({ baseUrl: `http://127.0.0.1:${http.port}` });
  const turnApi = new TurnApiClient(httpClient);
  const reader = createTranscriptReader(turnApi);
  const transcript = useTranscriptStore();
  const unbind = connectStores(client, { transcriptReader: reader });
  await client.connect();
  check("client connected", client.connected);

  // ── 3. 初始同步：projects/rooms/agents ──
  const synced =
    (await waitFor("project synced", () => projects.projectList.length >= 1)) &&
    (await waitFor("4 rooms synced", () => rooms.roomList.length >= 4)) &&
    (await waitFor("4 agents spawned", () => agents.agents.size >= 4));
  check("initial sync (project + 4 rooms + 4 agents)", synced);

  const roomByName = (name) => rooms.roomList.find((r) => r.name === name);
  check(
    "4 demo rooms by name",
    ["architecture", "frontend", "backend", "testing"].every((n) => roomByName(n)),
  );
  const demoProject = projects.projectList.find((project) => project.name === "demo-project");
  const demoProjectId = demoProject?.project_id;
  // Agent 创建走模板：模板身份由 Subject 的模板库提供，mock 只校验载荷形状。
  const MOCK_TEMPLATE_ID = "mock.template";
  const MOCK_TEMPLATE_REVISION = 1;
  const demoArchitectId = "demo-architect";
  const demoFrontendId = "demo-frontend";

  // ── 4. 成员多 room：architect 在 3 个 room（join 在场景 2.2s 处，等事件落地）──
  const architectRooms = () =>
    rooms.roomList.filter((r) =>
      (r.members ?? []).some(
        (m) =>
          m.subject === demoArchitectId &&
          m.subject_name === "architect" &&
          m.subject_type === "agent",
      ),
    );
  const joinedOk = await waitFor("architect joins 3 rooms", () => architectRooms().length === 3);
  check("architect member of 3 rooms", joinedOk);

  // ── 5. room chat：历史拉取 + room_send → ROOM_LOG_APPENDED 闭环 + pending 确认 ──
  const arch = roomByName("architecture");
  rooms.setActiveRoom(arch.room_id);
  const archTarget = { projectId: arch.project_id, roomId: arch.room_id };
  await reader.loadInitial(archTarget);
  await waitFor("scenario kickoff broadcast into architecture log", () =>
    transcript.entriesOf(archTarget).some((e) => e.author_type === "human"),
  );
  const roomHistory = await turnApi.roomTranscript(arch.project_id, arch.room_id);
  check(
    "room history via REST transcript",
    roomHistory.entries.some((entry) => entry.author_type === "human"),
  );

  const pending = chat.addPendingEntry({
    projectId: demoProjectId,
    to: arch.room_id,
    content: "smoke hello",
    agentName: "",
    roomId: arch.room_id,
  });
  const sendRes = await client.roomSend(arch.room_id, { message: "smoke hello" });
  check(
    "room_send COMMAND_RESULT success + entry echoed",
    sendRes.success && !!sendRes.data?.entry,
  );
  if (sendRes.success && sendRes.data?.entry?.id) {
    const id = sendRes.data.entry.id;
    chat.attachServerEntryId(
      archTarget,
      pending.clientSeq,
      id,
      transcript.entriesOf(archTarget).find((entry) => entry.entry_id === id),
    );
    await reader.refreshRoom(archTarget);
  }
  const echoOk = await waitFor(
    "ROOM_LOG_APPENDED confirms pending entry",
    () =>
      !(chat.entries ?? []).some((e) => e.content === "smoke hello" && e.pending) &&
      transcript.entriesOf(archTarget).some((e) => e.content === "smoke hello"),
  );
  check("pending echo confirmed & entry in room log", echoOk);

  // ── 6. seq 单调 ──
  const seqs = transcript.entriesOf(archTarget).map((e) => e.seq);
  check(
    "room log seq strictly increasing",
    seqs.every((s, i) => i === 0 || s > seqs[i - 1]),
  );

  // ── 6.5 定向发信（data.targets 约定）──
  const targetedRes = await client.roomSend(arch.room_id, {
    message: "targeted smoke",
    targets: [demoArchitectId],
  });
  check(
    "targeted room_send success + data.targets echoed",
    targetedRes.success &&
      JSON.stringify(targetedRes.data?.entry?.data?.targets) === `["${demoArchitectId}"]`,
  );
  const badTarget = await client.roomSend(arch.room_id, {
    message: "to nobody",
    targets: ["ghost"],
  });
  check(
    "invalid target rejected",
    !badTarget.success && /target not in room/.test(badTarget.error ?? ""),
  );
  const frontend = roomByName("frontend");
  const frontendTarget = { projectId: frontend.project_id, roomId: frontend.room_id };
  await reader.loadInitial(frontendTarget);
  const scenarioTargeted = await waitFor("scenario targeted message in frontend room", () =>
    transcript.entriesOf(frontendTarget).some((entry) => entry.targets.includes(demoFrontendId)),
  );
  check("scenario targeted entry visible in transcript", scenarioTargeted);

  // ── 6.6 Project-scoped Agent + Session/Branch v2 + 生命周期 ──
  const newProject = await client.createProject("smoke-project", {
    writableWorkspaces: [
      {
        locator: "/tmp/ghrah-smoke-project",
        name: "default",
        defaultForAgents: true,
      },
    ],
  });
  check("project_create success", newProject.success && !!newProject.data?.project?.project_id);
  const smokeProjectId = newProject.data?.project?.project_id;
  if (smokeProjectId) {
    const projectSynced = await waitFor("new project in store (PROJECT_CREATED)", () =>
      projects.projects.has(smokeProjectId),
    );
    check("PROJECT_CREATED updates projects store", projectSynced);

    const smokeAgentId = "smoke-architect";
    const smokeAgentTarget = {
      projectId: smokeProjectId,
      agentId: smokeAgentId,
      agentName: "architect",
    };
    const spawned = await client.spawnAgent(smokeProjectId, {
      name: "architect",
      agent_id: smokeAgentId,
      description: "same-name isolation smoke",
    });
    check("same-name agent spawn in second project", spawned.success);
    const agentsIsolated = await waitFor("same-name agents isolated by project", () => {
      const values = [...agents.agents.values()].filter((agent) => agent.agentName === "architect");
      return (
        values.some(
          (agent) => agent.projectId === demoProjectId && agent.agentId === demoArchitectId,
        ) &&
        values.some((agent) => agent.projectId === smokeProjectId && agent.agentId === smokeAgentId)
      );
    });
    check("same-name Agent projections remain project-scoped", agentsIsolated);

    const catalogLoaded = await chains.readCatalog(smokeAgentTarget);
    const firstSession = sessions.sessionsForAgent(smokeAgentTarget)[0]?.info;
    check("initial catalog contains the scoped root Session", catalogLoaded && !!firstSession);
    const secondSessionResult = await client.createSession(smokeAgentTarget, {
      originSessionId: firstSession?.session_id,
      originNodeId: firstSession?.root_node_id,
    });
    const secondSession = secondSessionResult.data;
    check(
      "second Root Session has independent root",
      secondSessionResult.success &&
        !!firstSession &&
        secondSession?.root_node_id !== firstSession.root_node_id,
    );
    if (firstSession && secondSession?.session_id) {
      const sessionTarget = { ...smokeAgentTarget, sessionId: secondSession.session_id };
      await client.activateSession(sessionTarget);
      const branchResult = await client.createBranch(sessionTarget, "smoke-retry", {
        fromNodeId: secondSession.root_node_id,
      });
      const branch = branchResult.data;
      const chainTarget = { ...sessionTarget, branchId: branch?.branch_id };
      await client.activateBranch(chainTarget);
      const firstHistory = await client.getChainHistory({
        ...smokeAgentTarget,
        sessionId: firstSession.session_id,
        branchId: firstSession.active_branch_id,
      });
      const secondHistory = await client.getChainHistory(chainTarget);
      check(
        "multi Session/Branch histories route independently",
        branchResult.success &&
          firstHistory.success &&
          secondHistory.success &&
          firstHistory.data?.session_id === firstSession.session_id &&
          secondHistory.data?.session_id === secondSession.session_id &&
          firstHistory.data?.nodes?.[0]?.id !== secondHistory.data?.nodes?.[0]?.id,
      );
      const eventsProjected = await waitFor(
        "Session/Branch events projected",
        () =>
          sessions.getSession(sessionTarget)?.info.root_node_id === secondSession.root_node_id &&
          sessions.activeSessionId(smokeAgentTarget) === sessionTarget.sessionId &&
          !!branch &&
          !!branches.getBranch(chainTarget) &&
          branches.activeBranchId(sessionTarget) === branch.branch_id,
      );
      check("Session/Branch v2 stores preserve explicit event scope", eventsProjected);

      const catalogRefreshed = await chains.readCatalog(smokeAgentTarget, true);
      const defaultBranchTarget = { ...sessionTarget, branchId: secondSession.active_branch_id };
      check(
        "catalog contains both the default and created branches of the second Session",
        catalogRefreshed &&
          !!branches.getBranch(defaultBranchTarget) &&
          !!branches.getBranch(chainTarget),
      );
    }

    const newRoom = await client.createRoom(smokeProjectId, "smoke-room");
    const smokeRoomId = newRoom.data?.room?.room_id;
    check("room_create success", newRoom.success && !!smokeRoomId);
    if (smokeRoomId) {
      const roomSynced = await waitFor("new room in store (ROOM_CREATED)", () =>
        rooms.rooms.has(smokeRoomId),
      );
      check("ROOM_CREATED updates rooms store", roomSynced);

      const join = await client.joinRoom(smokeRoomId, smokeAgentId, "agent", "architect");
      check("room_join success", join.success);
      const memberJoined = await waitFor("architect visible in smoke-room members", () =>
        (rooms.rooms.get(smokeRoomId)?.members ?? []).some(
          (member) => member.subject === smokeAgentId && member.subject_name === "architect",
        ),
      );
      check("ROOM_MEMBER_JOINED carries stable agent_id + subject_name", memberJoined);

      const leave = await client.leaveRoom(smokeRoomId, smokeAgentId);
      const memberLeft = await waitFor(
        "architect removed from smoke-room members",
        () =>
          !(rooms.rooms.get(smokeRoomId)?.members ?? []).some(
            (member) => member.subject === smokeAgentId,
          ),
      );
      check("room_leave success + ROOM_MEMBER_LEFT updates store", leave.success && memberLeft);

      await client.roomSend(smokeRoomId, { message: "survives archive" });
      const archived = await client.archiveRoom({
        projectId: smokeProjectId,
        roomId: smokeRoomId,
        expectedVersion: 1,
      });
      const roomArchived = await waitFor(
        "Room archived projection",
        () => !rooms.activeRooms.has(smokeRoomId) && rooms.archivedRooms.has(smokeRoomId),
      );
      check(
        "Room archive hides active Room and clears derived log",
        archived.success && roomArchived,
      );

      const restored = await client.restoreRoom({
        projectId: smokeProjectId,
        roomId: smokeRoomId,
        expectedVersion: 2,
      });
      const roomRestored = await waitFor("Room restored projection", () =>
        rooms.activeRooms.has(smokeRoomId),
      );
      const restoredHistory = await turnApi.roomTranscript(smokeProjectId, smokeRoomId);
      check(
        "Room restore preserves AppendOnly Log",
        restored.success &&
          roomRestored &&
          restoredHistory.entries.some((entry) => entry.content === "survives archive"),
      );

      const deleted = await client.deleteRoom({
        projectId: smokeProjectId,
        roomId: smokeRoomId,
        expectedVersion: 3,
      });
      const roomDeleted = await waitFor(
        "Room deleted projection",
        () => !rooms.activeRooms.has(smokeRoomId) && !rooms.archivedRooms.has(smokeRoomId),
      );
      check(
        "Room delete removes only Room log, not Agent",
        deleted.success && roomDeleted && agents.getAgent(smokeAgentTarget)?.status === "active",
      );
    }

    const cascadeRoom = await client.createRoom(smokeProjectId, "cascade-room");
    const cascadeRoomId = cascadeRoom.data?.room?.room_id;
    const archivedProject = await client.archiveProject({
      projectId: smokeProjectId,
      expectedVersion: 2,
    });
    const projectArchived = await waitFor(
      "Project archived projection",
      () =>
        projects.archivedProjectList.some((project) => project.project_id === smokeProjectId) &&
        agents.agentsForProject(smokeProjectId).length === 0,
    );
    check(
      "Project archive stops and clears derived Agent state",
      archivedProject.success && projectArchived,
    );

    const restoredProject = await client.restoreProject({
      projectId: smokeProjectId,
      expectedVersion: 3,
    });
    const projectRestored = await waitFor(
      "Project restored projection",
      () =>
        projects.projectList.some((project) => project.project_id === smokeProjectId) &&
        !!cascadeRoomId &&
        rooms.activeRooms.has(cascadeRoomId) &&
        agents.getAgent(smokeAgentTarget)?.runtimeStatus === "stopped" &&
        agents.activeAgentsForProject(smokeProjectId).length === 0,
    );
    check(
      "Project restore re-syncs Rooms without reviving stopped Agent",
      restoredProject.success && projectRestored,
    );

    const refusedDelete = await client.deleteProject({
      projectId: smokeProjectId,
      expectedVersion: 4,
      cascadeRooms: false,
    });
    check(
      "Project delete refuses remaining Rooms without cascade",
      refusedDelete.error === "project_has_rooms",
    );
    const deletedProject = await client.deleteProject({
      projectId: smokeProjectId,
      expectedVersion: 4,
      cascadeRooms: true,
    });
    const projectPurged = await waitFor(
      "Project cascade deletion projection",
      () =>
        !projects.projects.has(smokeProjectId) &&
        (!cascadeRoomId || !rooms.activeRooms.has(cascadeRoomId)) &&
        sessions.sessionsForAgent(smokeAgentTarget).length === 0,
    );
    check(
      "cascade Project delete invalidates all scoped projections",
      deletedProject.success && projectPurged,
    );
  }

  // ── 7. Project/Agent/Session/Branch-scoped ActionChain ──
  const chainOk = await waitFor(
    "action_chain_updated for architect",
    () =>
      [...chains.chains.values()].some(
        (chain) =>
          chain.target.projectId === demoProjectId &&
          chain.target.agentId === demoArchitectId &&
          chain.nodes.length > 0,
      ),
    25_000,
  );
  check("fully scoped ActionChain received", chainOk);

  // ── 8. HITL 单路径：scenario 12.6s 处 backend 触发 deploy 审批 ──
  const hitlOk = await waitFor(
    "hitl_request received",
    () => hitl.pendingRequests.length > 0,
    25_000,
  );
  check("HITL_REQUEST received", hitlOk);
  if (hitlOk) {
    const req = hitl.pendingRequests[0];
    await client.sendHitlResponse(req.promiseId, true);
    const resolved = await waitFor(
      "mock state hitl approved",
      () => state.pendingHitl.get(req.promiseId)?.status === "approved",
      5_000,
    );
    check("hitl_response approved by mock", resolved);
  }

  // ── 9. 重连 seq resume：断开后同 client 重连，回放不重复 ──
  const seqIdBefore = client.lastSeqId;
  await client.disconnect();
  await client.connect();
  const resumed = await waitFor("reconnected", () => client.connected, 10_000);
  check("reconnect succeeded", resumed && client.lastSeqId >= seqIdBefore);
  let dupes = 0;
  let allIncreasing = true;
  await reader.refreshRoom(archTarget);
  await reader.refreshRoom(frontendTarget);
  for (const { entries } of transcript.rooms.values()) {
    const seen = new Set();
    let prev = 0;
    for (const entry of entries) {
      if (seen.has(entry.entry_id)) dupes += 1;
      seen.add(entry.entry_id);
      if (entry.seq <= prev) allIncreasing = false;
      prev = entry.seq;
    }
  }
  check("no duplicate room log entries after resume", dupes === 0);
  check("seq still strictly increasing after resume", allIncreasing);
  await waitFor("post-reconnect sync", () => rooms.roomList.length >= 4, 10_000);

  const createdEntity = await client.createAgentEntity({
    project_id: demoProjectId,
    name: "smoke-entity",
    template_id: MOCK_TEMPLATE_ID,
    revision: MOCK_TEMPLATE_REVISION,
    start: false,
  });
  check("create a stopped persistent Agent", createdEntity.success);
  const stopped = AgentSnapshotSchema.parse(createdEntity.data);
  const entity = client.agent(demoProjectId, stopped.identity.agent_id);
  const started = await entity.start(stopped.specification_revision);
  const firstIncarnation = started.runtime.incarnation_id;
  check(
    "start preserves persistent identity",
    started.identity.agent_id === stopped.identity.agent_id &&
      started.runtime.availability === "online",
  );
  const { session } = await entity.context.createSession("smoke entity context", "Entity prompt");
  await entity.context.activateSession(session.session_id);
  const target = {
    projectId: demoProjectId,
    agentId: stopped.identity.agent_id,
    agentName: "smoke-entity",
  };
  const sentDirect = await client.sendMessage(target, "direct hello");
  check(
    "direct message gets deterministic reply",
    sentDirect.success && sentDirect.data.content.includes("direct hello"),
  );
  const inbox = await entity.mailbox.listInbox();
  const message = inbox.items.find((item) => item.message.content === "direct hello");
  check(
    "mailbox receipt links to ActionChain node",
    message?.deliveries[0].consumed_node_id != null,
  );
  const history = await entity.context.getHistory(session.session_id, session.active_branch_id);
  check(
    "context history contains the consumed message",
    history.nodes.some((node) =>
      node.messages_delta?.some((msg) =>
        msg.content_blocks?.some((block) => block.text === "direct hello"),
      ),
    ),
  );
  const stoppedEntity = await entity.stop(undefined, firstIncarnation);
  check(
    "stopped Agent retains context and mailbox",
    stoppedEntity.runtime.availability === "offline" &&
      (await entity.mailbox.listInbox()).items.length === 1 &&
      (await entity.context.getHistory(session.session_id, session.active_branch_id)).nodes
        .length === history.nodes.length,
  );
  const restarted = await entity.start(stoppedEntity.specification_revision);
  check(
    "restart rotates incarnation, retains active Session",
    restarted.runtime.incarnation_id !== firstIncarnation &&
      restarted.context.active_session_id === session.session_id,
  );

  const control = createAbilityControlClient(httpClient, { projectId: demoProjectId });
  const notifications = [];
  client.on(EventType.ABILITY_TREE_CHANGED, (event) => notifications.push(event));
  const admin = await control.admin(stopped.identity.agent_id);
  check(
    "HTTP management reads shared WS runtime",
    admin.lifecycle.state === "running" && admin.run_id === restarted.runtime.incarnation_id,
  );
  await control.revokeGrant(stopped.identity.agent_id, {
    alias: "ghrah-fs",
    expected_revision: admin.revision,
  });
  const revoked = await control.admin(stopped.identity.agent_id);
  await control.putGrant(stopped.identity.agent_id, {
    alias: "ghrah-fs",
    instance_id: "ghrah-fs",
    members: ["read_file"],
    expected_revision: revoked.revision,
  });
  check(
    "re-grant restores revoked ability from definition",
    (await control.admin(stopped.identity.agent_id)).grants.length === 1,
  );
  check(
    "HTTP writes broadcast WS invalidation",
    await waitFor("ability invalidation", () => notifications.length === 2),
  );
  const changes = await control.changes(stopped.identity.agent_id);
  check("ability audit is reconstructible via HTTP", changes.changes.length === 2);
  const stale = await client.request({
    type: CommandType.AGENT_ENTITY,
    payload: {
      ...stopped.identity,
      operation: { type: "stop", expected_incarnation_id: firstIncarnation },
    },
  });
  check(
    "stale incarnation cannot stop restarted Agent",
    !stale.success && stale.error === "agent_incarnation_conflict",
  );
  const peerCreated = await client.createAgentEntity({
    project_id: demoProjectId,
    name: "smoke-peer",
    template_id: MOCK_TEMPLATE_ID,
    revision: MOCK_TEMPLATE_REVISION,
    start: true,
  });
  const peer = AgentSnapshotSchema.parse(peerCreated.data);
  const peerTarget = {
    projectId: demoProjectId,
    agentId: peer.identity.agent_id,
    agentName: "smoke-peer",
  };
  const interAgent = await client.sendAgentMessage(target, peerTarget, "A to B", false);
  check(
    "inter-Agent ability receipt",
    interAgent.success && interAgent.data.response.includes("A to B"),
  );
  const outbox = await entity.mailbox.listOutbox();
  const peerInbox = await client.agent(demoProjectId, peer.identity.agent_id).mailbox.listInbox();
  check(
    "sender outbox and recipient inbox read the same message",
    outbox.items.at(-1)?.message.message_id === peerInbox.items[0]?.message.message_id,
  );

  // ── teardown ──
  unbind();
  await client.disconnect();
  cancelScenario();
  await http.close();
  await server.close();

  console.log(failures === 0 ? "\nSMOKE PASS" : `\nSMOKE FAIL (${failures} failures)`);
  process.exit(failures === 0 ? 0 : 1);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
