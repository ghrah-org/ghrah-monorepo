// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import type {
  ActionChainUpdatedPayload,
  AgentResponsePayload,
  AgentSpawnedPayload,
  AgentTerminatedPayload,
  BranchEventPayload,
  BranchLifecyclePayload,
  BranchListResultPayload,
  CommandResultPayload,
  ContextUsageUpdatedPayload,
  HITLRequestPayload,
  HITLResolvedPayload,
  ManifestAbilityEventPayload,
  ManifestAgentEventPayload,
  PluginCrashedPayload,
  PluginLifecyclePayload,
  PluginNegotiateResultPayload,
  ProjectAgentEventPayload,
  ProjectEventPayload,
  ProjectInfoPayload,
  RoomDeletedEventPayload,
  RoomEventPayload,
  RoomInfoPayload,
  RoomLogEventPayload,
  RoomMemberEventPayload,
  ServerMessage,
  SessionActivatedPayload,
  SessionArchivedPayload,
  SessionCreatedPayload,
  SessionDeletedPayload,
  SessionListResultPayload,
  TaskClaimEventPayload,
  TaskClaimListResultPayload,
  TaskDumpResultPayload,
  TaskEventPayload,
  TsHalfReport,
  TurnClosedPayload,
  TurnOpenedPayload,
  TurnWaitingHitlPayload,
} from "@ghrah/protocol";
import { CommandType, EventType, RecoveryProgressPayloadSchema, SystemType } from "@ghrah/protocol";
import { clearAgentDerived, clearProjectDerived, clearRoomDerived } from "./clear-derived.js";
import { applyProjectListResult } from "./project-projection.js";
import type { ObserverClient } from "./client.js";
import { createFrameBatcher, type FrameBatcher } from "./frame-batcher.js";
import { createHttpAbortController, HttpError } from "./http.js";
import { type AgentTarget, agentKey, type ChainTarget, type SessionTarget } from "./scope.js";
import { useAbilityAdminStore } from "./stores/ability-admin.js";
import { useAbilityPackagesStore } from "./stores/ability-packages.js";
import { useActionChainsStore } from "./stores/action-chains.js";
import { type AgentListItem, useAgentsStore } from "./stores/agents.js";
import { useBranchesStore } from "./stores/branches.js";
import { useChangesStore } from "./stores/changes.js";
import { useConnectionStore } from "./stores/connection.js";
import { useContextUsageStore } from "./stores/context-usage.js";
import { useHitlStore } from "./stores/hitl.js";
import { useManifestsStore } from "./stores/manifests.js";
import { usePluginsStore } from "./stores/plugins.js";
import { useProjectsStore } from "./stores/projects.js";
import { useRoomsStore } from "./stores/rooms.js";
import { useSessionsStore } from "./stores/sessions.js";
import { useTasksStore } from "./stores/tasks.js";
import { useTranscriptStore } from "./stores/transcript.js";
import type { TranscriptReader } from "./transcript-reader.js";
import type { TurnApiClient } from "./turn-api.js";

export interface ConnectStoresOptions {
  /** High-volume event batcher; defaults to requestAnimationFrame/microtask batching. */
  batcher?: FrameBatcher;
  /**
   * 宿主已装配的 TS 半清单（协商上报用）。必须在连接前就绪（快照语义）：
   * 连接后补装不会重发协商。observer-core 不知道插件目录/URL/import map。
   */
  tsHalfProvider?: () => TsHalfReport[];
  turnApi?: Pick<TurnApiClient, "hitlPending">;
  transcriptReader?: TranscriptReader;
}

function stringField(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function boolField(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

export function connectStores(
  client: ObserverClient,
  options: ConnectStoresOptions = {},
): () => void {
  const connection = useConnectionStore();
  const agents = useAgentsStore();
  const chains = useActionChainsStore();
  const unbindChainReader = chains.bindReader(client);
  const sessions = useSessionsStore();
  const branches = useBranchesStore();
  const hitl = useHitlStore();
  const changes = useChangesStore();
  const contextUsage = useContextUsageStore();
  const manifests = useManifestsStore();
  const rooms = useRoomsStore();
  const projects = useProjectsStore();
  const tasks = useTasksStore();
  const plugins = usePluginsStore();
  const abilityAdmin = useAbilityAdminStore();
  const abilityPackages = useAbilityPackagesStore();
  const batcher = options.batcher ?? createFrameBatcher();
  const transcript = options.transcriptReader;
  const roomActivity = transcript ? useTranscriptStore() : undefined;
  transcript?.onRoomUnavailable(clearRoomDerived);
  const pendingHitlReads = new Map<string, ReturnType<typeof createHttpAbortController>>();
  const restoredHitlAgents = new Set<string>();
  let restoreHitl = false;

  function cancelHitlRecovery() {
    restoreHitl = false;
    hitl.cancelPendingReads();
    for (const request of pendingHitlReads.values()) request.abort();
    pendingHitlReads.clear();
    restoredHitlAgents.clear();
  }

  async function recoverAgentHitl(target: AgentTarget) {
    const api = options.turnApi;
    if (!api || !restoreHitl) return;
    const key = agentKey(target);
    if (pendingHitlReads.has(key) || restoredHitlAgents.has(key)) return;
    const request = createHttpAbortController();
    const finish = hitl.beginPendingRead(target);
    pendingHitlReads.set(key, request);
    try {
      const result = await api.hitlPending(target.projectId, target.agentId, {
        signal: request.signal,
      });
      if (result.agent_id !== target.agentId) {
        throw new HttpError({
          code: "internal",
          status: 200,
          message: "待审批读面返回了错误的 Agent",
        });
      }
      if (finish(result.items)) restoredHitlAgents.add(key);
    } catch (error) {
      if (finish()) {
        const logger = (globalThis as { console?: { warn(...args: unknown[]): void } }).console;
        logger?.warn("读取待审批请求失败", target.projectId, target.agentId, error);
      }
    } finally {
      if (pendingHitlReads.get(key) === request) pendingHitlReads.delete(key);
    }
  }

  function discardAgentState(target: AgentTarget) {
    const key = agentKey(target);
    pendingHitlReads.get(key)?.abort();
    pendingHitlReads.delete(key);
    restoredHitlAgents.delete(key);
    transcript?.invalidateAgent(target.projectId, target.agentId, rooms.activeRooms, {
      restart: true,
    });
    clearAgentDerived(target);
  }

  /** 连接级协商 + 归因读通量（A10 连接半边；onConnected/onReconnected 互斥触发）。 */
  function syncPluginAndTaskState() {
    void client
      .pluginNegotiate(options.tsHalfProvider ? options.tsHalfProvider() : [])
      .then(() => undefined)
      .catch(() => undefined);
    void client
      .taskDump({})
      .then(() => undefined)
      .catch(() => undefined);
  }

  client.onConnected(() => {
    connection.setConnected();
    transcript?.resume();
    restoreHitl = options.turnApi !== undefined;
    syncPluginAndTaskState();
  });
  client.onDisconnected(() => {
    connection.setDisconnected();
    agents.clearRecoveryProgress();
    roomActivity?.resetActivity();
    transcript?.pause();
    chains.invalidateReads();
    cancelHitlRecovery();
  });
  client.onReconnecting(() => connection.setReconnecting());
  client.onReconnected(() => {
    connection.setConnected();
    transcript?.resume(true);
    cancelHitlRecovery();
    restoreHitl = options.turnApi !== undefined;
    syncPluginAndTaskState();
    // 动作链面板按当前作用域重读，Agent 名册和运行用量随项目同步。
    for (const [projectId] of projects.projects) {
      if (!projects.isProjectOperable(projectId)) continue;
      void client
        .listAgents(projectId)
        .then(() => undefined)
        .catch(() => undefined);
    }
    void abilityAdmin.reloadVisible();
    void abilityPackages.reloadIfVisible();
  });

  client.on(EventType.RECOVERY_PROGRESS, (msg: ServerMessage) => {
    const progress = RecoveryProgressPayloadSchema.safeParse(msg.payload);
    if (progress.success) {
      agents.onRecoveryProgress(progress.data, projects.projects.get(progress.data.project_id));
    }
  });

  client.on(EventType.AGENT_SPAWNED, (msg: ServerMessage) => {
    const payload = msg.payload as AgentSpawnedPayload;
    const project = projects.projects.get(payload.project_id);
    if (project?.archived_at != null) return;
    agents.onAgentSpawned(payload, project);
    const agentId = payload.agent_id || payload.config.agent_id;
    if (!agentId) return;
    const target = { projectId: payload.project_id, agentId, agentName: payload.name };
    chains.invalidateReads(target);
    void recoverAgentHitl(target);
    void abilityAdmin.markStale(payload.project_id, agentId);
  });
  client.on(EventType.AGENT_TERMINATED, (msg: ServerMessage) => {
    const payload = msg.payload as AgentTerminatedPayload;
    const target = agents.onAgentTerminated(payload);
    if (target) {
      const key = agentKey(target);
      pendingHitlReads.get(key)?.abort();
      pendingHitlReads.delete(key);
      restoredHitlAgents.delete(key);
      transcript?.invalidateAgent(target.projectId, target.agentId, rooms.activeRooms, {
        restart: true,
      });
    }
    if (payload.agent_id) void abilityAdmin.markStale(payload.project_id, payload.agent_id);
  });
  client.on(EventType.ABILITY_TREE_CHANGED, (msg: ServerMessage) => {
    const payload = msg.payload as { project_id?: unknown; agent_id?: unknown };
    const projectId = stringField(payload.project_id);
    const agentId = stringField(payload.agent_id);
    if (projectId && agentId) void abilityAdmin.markStale(projectId, agentId);
  });
  client.on(EventType.ABILITY_PACKAGE_CHANGED, () => {
    abilityAdmin.markGroupsStale();
    void abilityPackages.markStale();
  });

  client.on(EventType.ACTION_CHAIN_UPDATED, (msg: ServerMessage) => {
    const payload = msg.payload as ActionChainUpdatedPayload;
    const node = payload.node;
    if (!node) return;
    const context = node.metadata?.delivery_context;
    const scope =
      context && typeof context === "object" && "room_id" in context
        ? (stringField(context.room_id) ?? undefined)
        : undefined;
    if (connection.state === "connected" && msg.timestamp != null && node.turn_id) {
      roomActivity?.noteActivity(
        { projectId: payload.project_id, agentId: payload.agent_id },
        node.turn_id,
        scope,
        { kind: "node", at: msg.timestamp * 1000, node },
      );
    }
    batcher.add(() => {
      // U3b：branch 快照必须与 node 归桶一致——异常事件拒绝推进 Head，
      // 防止把 Head 写到 node 实际不归属的桶。
      const branchSnapshotConsistent =
        payload.branch == null || payload.branch.branch_id === node.created_on_branch_id;
      if (!chains.onActionChainUpdated(payload)) return;
      const target: ChainTarget = {
        projectId: payload.project_id,
        agentId: payload.agent_id,
        agentName: payload.agent_name,
        sessionId: node.session_id,
        branchId: node.created_on_branch_id,
      };
      changes.onActionChainNode(target, node);
      // commit 事件携带的权威 Branch 快照：只前移 Head（单调校验 + 不回退）。
      if (branchSnapshotConsistent && payload.branch?.branch_id) {
        branches.advanceHead(target, payload.branch, node);
      }
    });
  });

  client.on(EventType.HITL_REQUEST, (msg: ServerMessage) => {
    const payload = msg.payload as HITLRequestPayload;
    hitl.onHitlRequest(payload);
    transcript?.invalidateAgent(payload.project_id, payload.agent_id, rooms.activeRooms, {
      turnId: payload.turn_id ?? undefined,
    });
  });

  client.on(EventType.HITL_RESOLVED, (msg: ServerMessage) => {
    const payload = msg.payload as HITLResolvedPayload;
    hitl.removeRequest(payload.promise_id);
    transcript?.invalidateAgent(payload.project_id, payload.agent_id, rooms.activeRooms, {
      turnId: payload.turn_id ?? undefined,
    });
  });

  const transcriptEvents = [
    EventType.TURN_OPENED,
    EventType.TURN_WAITING_HITL,
    EventType.TURN_CLOSED,
    EventType.AGENT_RESPONSE,
  ] as const;
  if (transcript) {
    for (const event of transcriptEvents) {
      client.on(event, (msg: ServerMessage) => {
        if (event === EventType.AGENT_RESPONSE) {
          const payload = msg.payload as AgentResponsePayload;
          const roomId = stringField(payload.metadata?.room_id) ?? undefined;
          const turnId = stringField(payload.metadata?.turn_id) ?? undefined;
          if (connection.state === "connected" && msg.timestamp != null) {
            roomActivity?.noteActivity(
              { projectId: payload.project_id, agentId: payload.agent_id },
              turnId,
              roomId,
              { kind: "response", at: msg.timestamp * 1000 },
            );
          }
          transcript.invalidateAgent(payload.project_id, payload.agent_id, rooms.activeRooms, {
            roomId,
            turnId,
          });
        } else {
          const payload = msg.payload as
            TurnOpenedPayload | TurnWaitingHitlPayload | TurnClosedPayload;
          transcript.invalidateAgent(payload.project_id, payload.agent_id, rooms.activeRooms, {
            turnId: payload.turn_id,
          });
        }
      });
    }
  }

  client.on(EventType.CONTEXT_USAGE_UPDATED, (msg: ServerMessage) => {
    const payload = msg.payload as ContextUsageUpdatedPayload;
    if (
      connection.state === "connected" &&
      msg.timestamp != null &&
      (payload.phase === "pre_call" || payload.phase === "post_call")
    ) {
      roomActivity?.noteActivity(
        { projectId: payload.project_id, agentId: payload.agent_id },
        stringField(payload.turn_id) ?? undefined,
        undefined,
        {
          kind: payload.phase === "pre_call" ? "generating" : "model_returned",
          at: msg.timestamp * 1000,
        },
      );
    }
    batcher.add(() =>
      contextUsage.onContextUsageUpdated(
        msg.payload as ContextUsageUpdatedPayload,
        msg.timestamp ?? null,
      ),
    );
  });

  client.on(SystemType.COMMAND_RESULT, (msg: ServerMessage) => {
    const payload = msg.payload as CommandResultPayload;
    if (!payload.success || !payload.data) return;
    const data = payload.data as Record<string, unknown>;
    const context = client.getRequestContext(payload.request_id);
    const command =
      context?.command ??
      stringField((payload as unknown as Record<string, unknown>).original_command);

    if (command === CommandType.LIST_AGENTS && Array.isArray(data.agents)) {
      const list = data.agents as AgentListItem[];
      const projectId =
        stringField(context?.payload.project_id) ?? stringField(list[0]?.project_id);
      if (!projectId) return;
      const removed = agents.replaceProjectAgents(
        projectId,
        list,
        projects.projects.get(projectId),
      );
      for (const target of removed) discardAgentState(target);
      const targets = agents
        .agentsForProject(projectId)
        .map(({ projectId, agentId, agentName }) => ({
          projectId,
          agentId,
          agentName,
        }));
      if (projects.isProjectOperable(projectId)) {
        for (const target of targets) void recoverAgentHitl(target);
      }
      for (const target of targets) void client.getAgentInfo(target).catch(() => undefined);
    }

    if (command === CommandType.ROOM_LIST && Array.isArray(data.rooms)) {
      const list = data.rooms as RoomInfoPayload[];
      const projectId =
        stringField(context?.payload.project_id) ?? stringField(list[0]?.project_id);
      const requestedStatus = stringField(context?.payload.status);
      const status =
        requestedStatus === "archived" || requestedStatus === "active"
          ? requestedStatus
          : (list[0]?.status ?? "active");
      if (projectId) {
        const removed = rooms.replaceProjectRooms(projectId, list, status);
        for (const target of removed) clearRoomDerived(target, false);
      }
    }

    if (command === CommandType.GET_AGENT_INFO && data.context_usage != null) {
      const usage = data.context_usage as Record<string, unknown>;
      const target = {
        projectId: stringField(context?.payload.project_id) ?? stringField(data.project_id),
        agentId: stringField(context?.payload.agent_id) ?? stringField(data.agent_id),
        agentName: stringField(context?.payload.name) ?? stringField(data.agent_name),
      };
      const input = usage.real_input_tokens;
      if (target.projectId && target.agentId && typeof input === "number") {
        contextUsage.restoreSnapshot(
          {
            project_id: target.projectId,
            agent_id: target.agentId,
            agent_name: target.agentName ?? "",
            phase: "post_call",
            occupied_tokens:
              typeof usage.occupied_tokens === "number" ? usage.occupied_tokens : null,
            basis: stringField(usage.basis) ?? "anchor",
            budget_tokens: typeof usage.budget_tokens === "number" ? usage.budget_tokens : 0,
            budget_source: stringField(usage.budget_source),
            compact_threshold:
              typeof usage.compact_threshold === "number" ? usage.compact_threshold : null,
            real_input_tokens: input,
            real_output_tokens:
              typeof usage.real_output_tokens === "number" ? usage.real_output_tokens : null,
            real_cache_read_tokens:
              typeof usage.real_cache_read_tokens === "number"
                ? usage.real_cache_read_tokens
                : null,
            real_cache_write_tokens:
              typeof usage.real_cache_write_tokens === "number"
                ? usage.real_cache_write_tokens
                : null,
            compaction: null,
            iteration: null,
          },
          {
            input:
              typeof usage.cumulative_input_tokens === "number"
                ? usage.cumulative_input_tokens
                : input,
            output:
              typeof usage.cumulative_output_tokens === "number"
                ? usage.cumulative_output_tokens
                : 0,
            cache_read:
              typeof usage.cumulative_cache_read_tokens === "number"
                ? usage.cumulative_cache_read_tokens
                : 0,
          },
          msg.timestamp ?? null,
        );
      }
    }

    if (command === CommandType.PROJECT_LIST && Array.isArray(data.projects)) {
      applyProjectListResult(
        { projects: data.projects as ProjectInfoPayload[] },
        boolField(context?.payload.archived) ?? false,
      );
    }

    // 插件协商回执 → plugins store（权威结果，覆盖旧投影）。
    if (command === CommandType.PLUGIN_NEGOTIATE) {
      plugins.setNegotiationResult(data as unknown as PluginNegotiateResultPayload);
    }

    // task_dump 读通量 → tasks 归因投影重建（claims/evidence 全量替换）。
    if (command === CommandType.TASK_DUMP) {
      tasks.replaceFromDump(data as unknown as TaskDumpResultPayload);
    }

    // task_list_claims 查询回执 → claims 合并入 store（upsert，不触碰 tasks 投影）。
    if (command === CommandType.TASK_LIST_CLAIMS && Array.isArray(data.claims)) {
      const list = data as unknown as TaskClaimListResultPayload;
      for (const claim of list.claims) tasks.upsertClaim(claim);
    }
  });

  client.on(EventType.AGENT_ERROR, () => {
    // A dedicated runtime error projection can consume this later.
  });

  client.on(EventType.MANIFEST_ABILITY_CREATED, (msg: ServerMessage) =>
    manifests.onManifestAbilityCreated(msg.payload as ManifestAbilityEventPayload),
  );
  client.on(EventType.MANIFEST_ABILITY_UPDATED, (msg: ServerMessage) =>
    manifests.onManifestAbilityInvalidated(msg.payload as ManifestAbilityEventPayload),
  );
  client.on(EventType.MANIFEST_ABILITY_DELETED, (msg: ServerMessage) =>
    manifests.onManifestAbilityDeleted(msg.payload as ManifestAbilityEventPayload),
  );
  client.on(EventType.MANIFEST_AGENT_CREATED, (msg: ServerMessage) =>
    manifests.onManifestAgentCreated(msg.payload as ManifestAgentEventPayload),
  );
  client.on(EventType.MANIFEST_AGENT_UPDATED, (msg: ServerMessage) =>
    manifests.onManifestAgentInvalidated(msg.payload as ManifestAgentEventPayload),
  );
  client.on(EventType.MANIFEST_AGENT_DELETED, (msg: ServerMessage) =>
    manifests.onManifestAgentDeleted(msg.payload as ManifestAgentEventPayload),
  );

  client.on(EventType.ROOM_CREATED, (msg: ServerMessage) =>
    rooms.onRoomCreated(msg.payload as RoomEventPayload),
  );
  client.on(EventType.ROOM_UPDATED, (msg: ServerMessage) =>
    rooms.onRoomUpdated(msg.payload as RoomEventPayload),
  );
  client.on(EventType.ROOM_ARCHIVED, (msg: ServerMessage) => {
    const payload = msg.payload as RoomEventPayload;
    rooms.onRoomArchived(payload);
    clearRoomDerived({ projectId: payload.room.project_id, roomId: payload.room.room_id }, false);
  });
  client.on(EventType.ROOM_RESTORED, (msg: ServerMessage) => {
    const payload = msg.payload as RoomEventPayload;
    rooms.onRoomRestored(payload, projects.isProjectOperable(payload.room.project_id));
  });
  client.on(EventType.ROOM_DELETED, (msg: ServerMessage) => {
    const payload = msg.payload as RoomDeletedEventPayload;
    clearRoomDerived({ projectId: payload.project_id, roomId: payload.room_id });
  });
  client.on(EventType.ROOM_MEMBER_JOINED, (msg: ServerMessage) =>
    rooms.onRoomMemberJoined(msg.payload as RoomMemberEventPayload),
  );
  client.on(EventType.ROOM_MEMBER_LEFT, (msg: ServerMessage) =>
    rooms.onRoomMemberLeft(msg.payload as RoomMemberEventPayload),
  );
  client.on(EventType.ROOM_LOG_APPENDED, (msg: ServerMessage) => {
    const payload = msg.payload as RoomLogEventPayload;
    if (!payload.entry) return;
    const room = rooms.activeRooms.get(payload.entry.room_id);
    if (!room) return;
    const target = { projectId: room.project_id, roomId: room.room_id };
    const requestId = stringField(payload.entry.data?.request_id);
    if (requestId && payload.entry.id && payload.entry.author_type === "human") {
      transcript?.acknowledgeRoomLog(target, payload.entry.id, requestId);
    }
    transcript?.invalidate(target);
  });

  const ordinaryProjectEvent = (msg: ServerMessage) => {
    const payload = msg.payload as ProjectEventPayload | ProjectAgentEventPayload;
    projects.onProjectEvent(payload);
    agents.applyProjectRuntimeState(payload.project);
    if (msg.type === EventType.PROJECT_RESUMED) void syncProject(payload.project.project_id);
  };
  client.on(EventType.PROJECT_CREATED, ordinaryProjectEvent);
  client.on(EventType.PROJECT_UPDATED, ordinaryProjectEvent);
  client.on(EventType.PROJECT_PAUSED, ordinaryProjectEvent);
  client.on(EventType.PROJECT_RESUMED, ordinaryProjectEvent);
  client.on(EventType.PROJECT_STOPPED, ordinaryProjectEvent);
  client.on(EventType.PROJECT_RECOVERY_SET, ordinaryProjectEvent);
  client.on(EventType.PROJECT_AGENT_ADDED, (msg: ServerMessage) => {
    const payload = msg.payload as ProjectAgentEventPayload;
    projects.onProjectEvent(payload);
    void syncProject(payload.project.project_id);
  });
  client.on(EventType.PROJECT_AGENT_REMOVED, (msg: ServerMessage) => {
    const payload = msg.payload as ProjectAgentEventPayload;
    projects.onProjectEvent(payload);
    if (!payload.agent_id) return;
    const target: AgentTarget = {
      projectId: payload.project.project_id,
      agentId: payload.agent_id,
      agentName: payload.agent_name,
    };
    agents.removeAgent(target);
    discardAgentState(target);
  });
  client.on(EventType.PROJECT_ARCHIVED, (msg: ServerMessage) => {
    const payload = msg.payload as ProjectEventPayload;
    projects.onProjectEvent(payload);
    clearProjectDerived(payload.project.project_id);
  });
  client.on(EventType.PROJECT_RESTORED, (msg: ServerMessage) => {
    const payload = msg.payload as ProjectEventPayload;
    projects.onProjectEvent(payload);
    clearProjectDerived(payload.project.project_id);
    void syncProject(payload.project.project_id);
  });
  client.on(EventType.PROJECT_DELETED, (msg: ServerMessage) => {
    const payload = msg.payload as ProjectEventPayload;
    clearProjectDerived(payload.project.project_id);
    projects.onProjectDeleted(payload);
  });

  client.on(EventType.SESSION_CREATED, (msg: ServerMessage) =>
    sessions.onSessionCreated(msg.payload as SessionCreatedPayload),
  );
  client.on(EventType.SESSION_ACTIVATED, (msg: ServerMessage) =>
    sessions.onSessionActivated(msg.payload as SessionActivatedPayload),
  );
  const removeSession = (msg: ServerMessage) => {
    const target = sessions.removeSession(
      msg.payload as SessionArchivedPayload | SessionDeletedPayload,
    );
    if (!target) return;
    chains.invalidateCatalog(target);
    branches.clearSession(target);
    chains.clearSession(target);
  };
  client.on(EventType.SESSION_ARCHIVED, removeSession);
  client.on(EventType.SESSION_DELETED, removeSession);
  client.on(EventType.SESSION_LIST_RESULT, (msg: ServerMessage) => {
    const payload = msg.payload as SessionListResultPayload;
    if (!payload.project_id || !payload.agent_id || !payload.agent_name) return;
    const target: AgentTarget = {
      projectId: payload.project_id,
      agentId: payload.agent_id,
      agentName: payload.agent_name,
    };
    // 推送路径（无请求发起时刻）：事件已落地状态优先，推送只补缺失实体
    // 与未覆盖指针——防离散事件先到、推送旧快照晚到时回退（M3）。
    sessions.mergePushedAgentSessions(target, payload.sessions, payload.active_session_id || null);
  });

  client.on(EventType.BRANCH_CREATED, (msg: ServerMessage) =>
    branches.onBranchCreated(msg.payload as BranchEventPayload),
  );
  client.on(EventType.BRANCH_ACTIVATED, (msg: ServerMessage) =>
    branches.onBranchActivated(msg.payload as BranchEventPayload),
  );
  const removeBranch = (msg: ServerMessage) => {
    const target = branches.removeBranch(msg.payload as BranchLifecyclePayload);
    if (target) {
      chains.invalidateCatalog(target);
      chains.clearChain(target);
    }
  };
  client.on(EventType.BRANCH_ARCHIVED, removeBranch);
  client.on(EventType.BRANCH_DELETED, removeBranch);
  client.on(EventType.BRANCH_LIST_RESULT, (msg: ServerMessage) => {
    const payload = msg.payload as BranchListResultPayload;
    if (!payload.project_id || !payload.agent_id || !payload.agent_name || !payload.session_id) {
      return;
    }
    const target: SessionTarget = {
      projectId: payload.project_id,
      agentId: payload.agent_id,
      agentName: payload.agent_name,
      sessionId: payload.session_id,
    };
    // 同 SESSION_LIST_RESULT：事件已落地状态优先，推送只补缺失（M3）。
    branches.mergePushedSessionBranches(target, payload.branches, payload.active_branch_id || null);
  });

  const taskEventTypes = [
    EventType.TASK_CREATED,
    EventType.TASK_UPDATED,
    EventType.TASK_ASSIGNED,
    EventType.TASK_STARTED,
    EventType.TASK_COMPLETED,
    EventType.TASK_FAILED,
    EventType.TASK_CANCELED,
    EventType.TASK_BLOCKED,
    EventType.TASK_DELETED,
  ] as const;
  for (const eventType of taskEventTypes) {
    client.on(eventType, (msg: ServerMessage) =>
      tasks.onTaskEvent(eventType, msg.payload as TaskEventPayload),
    );
  }

  // 归因切面：TASK_DELIVERED/VERIFIED/REJECTED（task + claim 信封）。
  for (const eventType of [
    EventType.TASK_DELIVERED,
    EventType.TASK_VERIFIED,
    EventType.TASK_REJECTED,
  ]) {
    client.on(eventType, (msg: ServerMessage) =>
      tasks.onClaimEvent(eventType, msg.payload as TaskClaimEventPayload),
    );
  }

  // 插件域事件：lifecycle/crashed 落 plugins store；negotiated → 重发协商（A10 变更半边）。
  client.on(EventType.PLUGIN_ENABLED, (msg: ServerMessage) =>
    plugins.onLifecycleEvent(msg.payload as PluginLifecyclePayload),
  );
  client.on(EventType.PLUGIN_DISABLED, (msg: ServerMessage) =>
    plugins.onLifecycleEvent(msg.payload as PluginLifecyclePayload),
  );
  client.on(EventType.PLUGIN_CRASHED, (msg: ServerMessage) =>
    plugins.onCrashed(msg.payload as PluginCrashedPayload),
  );
  client.on(EventType.PLUGIN_NEGOTIATED, (_msg: ServerMessage) => {
    void client
      .pluginNegotiate(options.tsHalfProvider ? options.tsHalfProvider() : [])
      .then(() => undefined)
      .catch(() => undefined);
  });

  const eventTypes = [
    EventType.RECOVERY_PROGRESS,
    EventType.AGENT_SPAWNED,
    EventType.AGENT_TERMINATED,
    EventType.ACTION_CHAIN_UPDATED,
    EventType.CONTEXT_USAGE_UPDATED,
    EventType.HITL_REQUEST,
    EventType.HITL_RESOLVED,
    EventType.AGENT_ERROR,
    EventType.MANIFEST_ABILITY_CREATED,
    EventType.MANIFEST_ABILITY_UPDATED,
    EventType.MANIFEST_ABILITY_DELETED,
    EventType.MANIFEST_AGENT_CREATED,
    EventType.MANIFEST_AGENT_UPDATED,
    EventType.MANIFEST_AGENT_DELETED,
    EventType.ROOM_CREATED,
    EventType.ROOM_UPDATED,
    EventType.ROOM_ARCHIVED,
    EventType.ROOM_RESTORED,
    EventType.ROOM_DELETED,
    EventType.ROOM_MEMBER_JOINED,
    EventType.ROOM_MEMBER_LEFT,
    EventType.ROOM_LOG_APPENDED,
    EventType.PROJECT_CREATED,
    EventType.PROJECT_UPDATED,
    EventType.PROJECT_ARCHIVED,
    EventType.PROJECT_RESTORED,
    EventType.PROJECT_PAUSED,
    EventType.PROJECT_RESUMED,
    EventType.PROJECT_STOPPED,
    EventType.PROJECT_RECOVERY_SET,
    EventType.PROJECT_AGENT_ADDED,
    EventType.PROJECT_AGENT_REMOVED,
    EventType.PROJECT_DELETED,
    EventType.SESSION_CREATED,
    EventType.SESSION_ACTIVATED,
    EventType.SESSION_ARCHIVED,
    EventType.SESSION_DELETED,
    EventType.SESSION_LIST_RESULT,
    EventType.BRANCH_CREATED,
    EventType.BRANCH_ACTIVATED,
    EventType.BRANCH_ARCHIVED,
    EventType.BRANCH_DELETED,
    EventType.BRANCH_LIST_RESULT,
    ...taskEventTypes,
  ] as const;

  async function syncProject(projectId: string) {
    if (!projects.isProjectOperable(projectId)) return;
    await Promise.all([
      client.listAgents(projectId).catch(() => undefined),
      client.listRooms(projectId, "active").catch(() => undefined),
    ]);
  }

  return () => {
    for (const eventType of eventTypes) client.off(eventType);
    client.off(SystemType.COMMAND_RESULT);
    client.clearLifecycleCallbacks();
    agents.clearRecoveryProgress();
    if (transcript) {
      for (const eventType of transcriptEvents) client.off(eventType);
      roomActivity?.resetActivity();
      transcript.dispose();
    }
    cancelHitlRecovery();
    batcher.cancel();
    unbindChainReader();
  };
}
