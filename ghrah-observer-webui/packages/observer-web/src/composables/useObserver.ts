// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import {
  type AgentManifestInfo,
  type AgentTarget,
  type ChainTarget,
  type CreateProjectOptions,
  connectStores,
  createTranscriptReader,
  deriveHttpBase,
  extractAbilityList,
  extractAgentList,
  extractValidationResult,
  type ListProjectsOptions,
  ObserverClient,
  HttpClient,
  projectControlClient,
  resolveProjectApiMode,
  RestProjectObserverClient,
  type RollbackPreviewOptions,
  type RoomHistoryPosition,
  type RoomSendOptions,
  type RoomTarget,
  type SessionTarget,
  type TranscriptReader,
  TurnApiClient,
  useActionChainsStore,
  useAgentsStore,
  useBranchesStore,
  useChangesStore,
  useChatStore,
  useConnectionStore,
  useHitlStore,
  useManifestsStore,
  useProjectsStore,
  useRoomsStore,
  useSessionsStore,
  useTranscriptStore,
} from "@ghrah/observer-core";
import {
  type AbilityDefinitionPayload,
  type AgentConfigPayload,
  type ContentBlock,
  DeliveryViewSchema,
  RoomLogEntryPayloadSchema,
  type TurnRollbackPreviewView,
} from "@ghrah/protocol";
import { ref, shallowRef, watch } from "vue";
import { i18n } from "@/i18n";
import { usePlugins } from "@/composables/usePlugins";

const client = shallowRef<ObserverClient | null>(null);
const error = ref<string | null>(null);
let observer: {
  client: ObserverClient;
  reader: TranscriptReader;
  turnApi: TurnApiClient;
  unbind: () => void;
} | null = null;
let connectionAttempt = 0;
let focusAttempt = 0;

// ── 导航状态持久化（active project/room → localStorage） ──

const NAV_STORAGE_KEY = "ghrah-nav";
let navPersistenceStarted = false;

interface NavState {
  projectId: string | null;
  roomId: string | null;
}

function readNavState(): NavState | null {
  try {
    const raw = localStorage.getItem(NAV_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<NavState>;
    return {
      projectId: typeof parsed.projectId === "string" ? parsed.projectId : null,
      roomId: typeof parsed.roomId === "string" ? parsed.roomId : null,
    };
  } catch {
    return null;
  }
}

async function withClient<T>(fn: (c: ObserverClient) => Promise<T>): Promise<T | null> {
  if (!client.value) return null;
  try {
    return await fn(client.value);
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
    return null;
  }
}

export function useObserver() {
  const connection = useConnectionStore();
  const agents = useAgentsStore();
  const actionChains = useActionChainsStore();
  const hitl = useHitlStore();
  const chat = useChatStore();
  const changes = useChangesStore();
  const manifests = useManifestsStore();
  const rooms = useRoomsStore();
  const projects = useProjectsStore();

  // 首次使用时注册持久化 watch（需在 active pinia 语境下调用）。
  if (!navPersistenceStarted && typeof localStorage !== "undefined") {
    navPersistenceStarted = true;
    watch([() => projects.activeProjectId, () => rooms.activeRoomId], ([projectId, roomId]) => {
      try {
        localStorage.setItem(NAV_STORAGE_KEY, JSON.stringify({ projectId, roomId }));
      } catch {
        // 忽略存储失败（如隐私模式）
      }
    });
  }

  async function releaseConnection() {
    const previous = observer;
    observer = null;
    client.value = null;
    if (!previous) return;
    previous.unbind();
    actionChains.clearAll();
    useSessionsStore().clearAll();
    useBranchesStore().clearAll();
    chat.clearAll();
    chat.clearBlockLoss();
    hitl.clearAll();
    await previous.client.disconnect();
  }

  async function connect(serverUrl?: string) {
    const url = serverUrl ?? connection.serverUrl;
    const attempt = ++connectionAttempt;
    await releaseConnection();
    if (attempt !== connectionAttempt) return;

    connection.setConnecting();
    error.value = null;

    // 插件清单必须先于连接就绪（连接后补装不会重发协商）；失败走空清单。
    try {
      const { loadManifest, tsHalfProvider } = usePlugins();
      await loadManifest();
      if (attempt !== connectionAttempt) return;
      const mode = resolveProjectApiMode();
      const obsClient =
        mode === "rest"
          ? new RestProjectObserverClient(url, projectControlClient())
          : new ObserverClient(url);
      const turnApi = new TurnApiClient(
        new HttpClient({
          baseUrl: url === connection.serverUrl ? connection.httpBaseUrl : deriveHttpBase(url),
          token: connection.apiToken,
        }),
      );
      const reader = createTranscriptReader(turnApi);
      const unbind = connectStores(obsClient, {
        tsHalfProvider,
        turnApi,
        transcriptReader: reader,
      });
      observer = { client: obsClient, reader, turnApi, unbind };
      obsClient.onReconnected(() => {
        if (projects.activeProjectId) void focusProject(projects.activeProjectId);
      });

      await obsClient.connect();
      if (attempt !== connectionAttempt) return;
      client.value = obsClient;

      // 初始同步完成后恢复持久化的 active project/room。
      const saved = readNavState();
      if (saved?.projectId && projects.projects.has(saved.projectId)) {
        projects.setActiveProject(saved.projectId);
      }
      if (projects.activeProjectId) void focusProject(projects.activeProjectId);
      if (saved?.roomId && rooms.rooms.has(saved.roomId)) {
        await switchRoom(saved.roomId);
      }
    } catch (err) {
      if (attempt !== connectionAttempt) return;
      await releaseConnection();
      if (attempt !== connectionAttempt) return;
      connection.setDisconnected();
      error.value = err instanceof Error ? err.message : String(err);
    }
  }

  async function disconnect() {
    const attempt = ++connectionAttempt;
    await releaseConnection();
    if (attempt === connectionAttempt) connection.setDisconnected();
  }

  async function autoConnect() {
    return connect(connection.serverUrl);
  }

  async function sendMessage(target: AgentTarget, content: string) {
    return withClient((c) => c.sendMessage(target, content));
  }

  async function sendAgentMessage(
    source: AgentTarget,
    target: AgentTarget,
    content: string,
    fireAndForget: boolean,
  ) {
    return withClient((c) => c.sendAgentMessage(source, target, content, fireAndForget));
  }

  async function getAgentInfo(target: AgentTarget) {
    return withClient((c) => c.getAgentInfo(target));
  }

  async function registerAbility(target: AgentTarget, ability: AbilityDefinitionPayload) {
    return withClient((c) => c.registerAbility(target, ability));
  }

  async function listShellAllow(projectId: string) {
    const http = new HttpClient({ baseUrl: connection.httpBaseUrl, token: connection.apiToken });
    return http.get<{
      project_id: string;
      entries: { kind: "exact" | "class"; key: string; label: string; created_at: string }[];
      builtins: { key: string; label: string; readonly: boolean }[];
    }>(`/api/v1/projects/${encodeURIComponent(projectId)}/shell-allow`);
  }
  async function deleteShellAllow(projectId: string, kind: "exact" | "class", key: string) {
    const http = new HttpClient({ baseUrl: connection.httpBaseUrl, token: connection.apiToken });
    await http.delete(
      `/api/v1/projects/${encodeURIComponent(projectId)}/shell-allow/${kind}/${encodeURIComponent(key)}`,
    );
  }

  async function rememberShellCommand(
    projectId: string,
    kind: "exact" | "class",
    key: string,
    label: string,
  ) {
    const http = new HttpClient({ baseUrl: connection.httpBaseUrl, token: connection.apiToken });
    await http.post(`/api/v1/projects/${encodeURIComponent(projectId)}/shell-allow`, {
      kind,
      key,
      label,
    });
  }

  async function sendHitlResponse(promiseId: string, approved: boolean, reason?: string) {
    const result = await withClient((c) => c.sendHitlResponse(promiseId, approved, reason));
    // 仅在回执成功时移除卡片；失败（promise 过期/送达失败）保留待重试
    if (result !== null && result.success) {
      hitl.removeRequest(promiseId);
    }
  }

  async function spawnAgent(config: AgentConfigPayload, manifestRef?: string | null) {
    const projectId = projects.activeProjectId;
    if (!projectId) return null;
    return withClient((c) => c.spawnAgent(projectId, config, null, manifestRef ?? null));
  }

  async function terminateAgent(target: AgentTarget) {
    return withClient((c) => c.terminateAgent(target));
  }

  async function turnAbort(
    target: AgentTarget,
    options?: { turnId?: string; sessionId?: string; reason?: string },
  ) {
    return withClient((c) => c.turnAbort(target, options));
  }

  async function turnRollback(
    target: AgentTarget,
    options: { turnId: string; target?: "base" | "node"; nodeId?: string | null },
  ) {
    return withClient((c) => c.turnRollback(target, options));
  }

  /**
   * 读回滚预览；未连接时返回 null（组件按未连接处理）。
   *
   * HTTP / 协议错误原样抛出，保留 `HttpError.code` / `status` / `message`，
   * 供调用方按 `turn_active` / `already_rolled_back` 等稳定码分支；
   * 不写共享 `error`，避免与全局提示重复。
   */
  async function loadRollbackPreview(
    projectId: string,
    agentId: string,
    turnId: string,
    options?: RollbackPreviewOptions,
  ): Promise<TurnRollbackPreviewView | null> {
    const current = observer;
    if (!current) return null;
    return current.turnApi.rollbackPreview(projectId, agentId, turnId, options);
  }

  async function agentCompactContext(target: AgentTarget) {
    return withClient((c) => c.agentCompactContext(target));
  }

  async function agentReset(target: AgentTarget) {
    return withClient((c) => c.agentReset(target));
  }

  // ── Room / Project / 导航 ──

  /** 人类向 room 发消息（author 默认对齐 DEFAULT_HUMAN_AUTHOR）。 */
  async function roomSend(
    target: RoomTarget,
    clientSeq: number,
    content: string,
    targets?: string[],
    blocks?: ContentBlock[],
    options?: RoomSendOptions,
  ) {
    const current = observer;
    if (!current || connection.state !== "connected" || !isActiveRoom(target)) return null;
    current.reader.invalidate(target);
    try {
      const result = await current.client.roomSend(
        target.roomId,
        {
          message: content,
          ...(targets && targets.length > 0 ? { targets } : {}),
          ...(blocks && blocks.length > 0 ? { content_blocks: blocks } : {}),
        },
        undefined,
        undefined,
        options,
      );
      if (observer !== current) return undefined;
      if (result.success) {
        const data = result.data;
        const entry = RoomLogEntryPayloadSchema.safeParse(
          data !== null && typeof data === "object" && "entry" in data ? data.entry : undefined,
        );
        if (
          !entry.success ||
          !entry.data.id ||
          entry.data.room_id !== target.roomId ||
          entry.data.author_type !== "human"
        ) {
          return { ...result, success: false, error: null };
        }
        current.reader.acknowledgeSend(target, clientSeq, entry.data.id);
      }
      return result;
    } catch (err) {
      if (observer !== current) return undefined;
      throw err;
    }
  }

  async function listRooms(projectId?: string | null, status?: string | null) {
    return withClient((c) => c.listRooms(projectId ?? undefined, status ?? undefined));
  }

  async function createRoom(projectId: string, name: string) {
    return withClient((c) => c.createRoom(projectId, name));
  }

  async function updateRoom(roomId: string, name: string, expectedVersion: number) {
    return withClient((c) => c.updateRoom(roomId, name, expectedVersion));
  }

  async function archiveRoom(roomId: string, expectedVersion: number) {
    return withClient((c) => c.archiveRoom({ roomId, expectedVersion }));
  }

  async function deleteRoom(roomId: string, expectedVersion: number) {
    return withClient((c) => c.deleteRoom({ roomId, expectedVersion }));
  }

  async function restoreRoom(roomId: string, expectedVersion: number) {
    return withClient((c) => c.restoreRoom({ roomId, expectedVersion }));
  }

  async function joinRoom(
    roomId: string,
    subject: string,
    subjectType: "agent" | "human",
    subjectName?: string,
  ) {
    return withClient((c) => c.joinRoom(roomId, subject, subjectType, subjectName));
  }

  async function leaveRoom(roomId: string, subject: string) {
    return withClient((c) => c.leaveRoom(roomId, subject));
  }

  function isActiveRoom(target: RoomTarget) {
    return rooms.activeRooms.get(target.roomId)?.project_id === target.projectId;
  }

  async function loadTranscript(roomId: string) {
    const room = rooms.activeRooms.get(roomId);
    if (room) await observer?.reader.loadInitial({ projectId: room.project_id, roomId });
  }

  async function loadOlder(target: RoomTarget, includeArchived?: boolean) {
    if (isActiveRoom(target)) await observer?.reader.loadOlder(target, includeArchived);
  }

  async function loadHistoryGap(target: RoomTarget) {
    if (isActiveRoom(target)) await observer?.reader.loadHistoryGap(target);
  }

  function rememberRoomHistory(target: RoomTarget, position: RoomHistoryPosition | null) {
    observer?.reader.setHistoryPosition(target, position);
  }

  async function refreshRoom(target: RoomTarget, turnId?: string) {
    if (isActiveRoom(target)) await observer?.reader.refreshRoom(target, turnId);
  }

  async function archiveRoomHistory(target: RoomTarget) {
    const current = observer;
    if (!current || connection.state !== "connected" || !isActiveRoom(target))
      throw new Error("room_history_unavailable");
    const changed = await current.turnApi.archiveRoomHistory(target.projectId, target.roomId);
    if (observer === current && isActiveRoom(target)) await current.reader.resetRoomHistory(target);
    return changed;
  }

  function roomDelivery(target: RoomTarget, entryId: string, deliveryId: string) {
    const current = observer;
    if (!current || connection.state !== "connected" || !isActiveRoom(target))
      throw new Error("delivery_unavailable");
    const entry = useTranscriptStore()
      .entriesOf(target)
      .find((item) => item.entry_id === entryId);
    const delivery = entry?.deliveries.find((item) => item.delivery_id === deliveryId);
    if (!entry?.message_id || !delivery || delivery.message_id !== entry.message_id) {
      throw new Error("delivery_not_found");
    }
    const mailbox = current.client.agent(target.projectId, delivery.recipient_id).mailbox;
    return { current, delivery, mailbox };
  }

  async function checkRoomDeliveryRetry(target: RoomTarget, entryId: string, deliveryId: string) {
    const { current, delivery, mailbox } = roomDelivery(target, entryId, deliveryId);
    const result = await mailbox.getMessage(delivery.message_id);
    const view = DeliveryViewSchema.array().safeParse(result.deliveries);
    if (observer !== current || !view.success) return false;
    return view.data.some(
      (item) =>
        item.delivery_id === deliveryId &&
        item.message_id === delivery.message_id &&
        item.recipient_id === delivery.recipient_id &&
        (item.state === "failed" || item.state === "interrupted") &&
        !item.consumed_node_id &&
        !item.blocked_reason &&
        !item.result_ready,
    );
  }

  async function changeRoomDelivery(
    target: RoomTarget,
    entryId: string,
    deliveryId: string,
    action: "cancel" | "retry",
  ) {
    const { current, delivery, mailbox } = roomDelivery(target, entryId, deliveryId);
    try {
      if (action === "cancel" && !delivery.cancelable) throw new Error("delivery_not_cancelable");
      await mailbox[action](deliveryId);
    } finally {
      if (observer === current) {
        await current.reader
          .refreshEntry(target, entryId)
          .catch(() => current.reader.invalidate(target));
      }
    }
  }

  async function loadTurnDetail(roomId: string, turnId: string, older = false) {
    const room = rooms.activeRooms.get(roomId);
    if (room)
      await observer?.reader.loadTurnDetail({ projectId: room.project_id, roomId }, turnId, older);
  }

  async function loadRecoveryBranch(target: ChainTarget): Promise<boolean> {
    const current = observer;
    const sessions = useSessionsStore();
    const branches = useBranchesStore();
    const available = () => observer === current && agents.getAgent(target) !== undefined;
    if (!current || !available()) return false;
    try {
      const known = () => sessions.getSession(target) && branches.getBranch(target);
      if (!known() && !(await actionChains.readCatalog(target, true))) return false;
      if (!available() || !known() || branches.getBranch(target)?.info.lifecycle === "deleted")
        return false;
      return (await actionChains.readHistory(target)) && available() && !!known();
    } catch {
      return false;
    }
  }

  async function listProjects(options: ListProjectsOptions = {}) {
    return withClient((c) => c.listProjects(options));
  }

  async function createProject(name: string, options: CreateProjectOptions) {
    return withClient((c) => c.createProject(name, options));
  }

  async function updateProject(
    projectId: string,
    fields: {
      name?: string | null;
      description?: string | null;
      manifestRef?: string | null;
      expectedVersion?: number | null;
      shellCwd?: string | null;
    },
  ) {
    return withClient((c) => c.updateProject(projectId, fields));
  }

  async function archiveProject(projectId: string, expectedVersion: number) {
    return withClient((c) => c.archiveProject({ projectId, expectedVersion }));
  }

  async function restoreProject(projectId: string, expectedVersion: number) {
    return withClient((c) => c.restoreProject({ projectId, expectedVersion }));
  }

  async function deleteProject(projectId: string, expectedVersion: number, cascadeRooms = false) {
    return withClient((c) => c.deleteProject({ projectId, expectedVersion, cascadeRooms }));
  }

  async function listAgents(projectId: string) {
    return withClient((c) => c.listAgents(projectId));
  }

  async function listSessions(target: AgentTarget) {
    return withClient((c) => c.listSessions(target));
  }

  async function createSession(target: AgentTarget, options: { originSessionId?: string } = {}) {
    return withClient((c) =>
      c.createSession(target, {
        originSessionId: options.originSessionId,
      }),
    );
  }

  async function activateSession(target: SessionTarget) {
    return withClient((c) => c.activateSession(target));
  }

  async function archiveSession(target: SessionTarget) {
    return withClient((c) => c.archiveSession(target));
  }

  async function deleteSession(target: SessionTarget) {
    return withClient((c) => c.deleteSession(target));
  }

  async function listBranches(target: SessionTarget) {
    return withClient((c) => c.listBranches(target));
  }

  async function createBranch(
    target: SessionTarget,
    name: string,
    options: { fromNodeId?: string; parentBranchId?: string } = {},
  ) {
    return withClient((c) =>
      c.createBranch(target, name, {
        fromNodeId: options.fromNodeId,
        parentBranchId: options.parentBranchId,
      }),
    );
  }

  async function activateBranch(target: ChainTarget) {
    return withClient((c) => c.activateBranch(target));
  }

  async function archiveBranch(target: ChainTarget) {
    return withClient((c) => c.archiveBranch(target));
  }

  async function deleteBranch(target: ChainTarget) {
    return withClient((c) => c.deleteBranch(target));
  }

  /** 切换 active room；缓存缺失时拉历史。 */
  async function switchRoom(roomId: string | null) {
    rooms.setActiveRoom(roomId);
    if (roomId === null) return;
    const current = observer;
    try {
      await loadTranscript(roomId);
    } catch (err) {
      if (observer === current && rooms.activeRoomId === roomId) {
        error.value = err instanceof Error ? err.message : String(err);
      }
    }
  }

  /** 只在当前连接、当前项目显示本次恢复的结果，切换和浏览不等待启动。 */
  async function focusProject(projectId: string) {
    const current = client.value;
    if (!current || connection.state !== "connected") return;
    const attempt = ++focusAttempt;
    projects.recoveryError = null;
    const isCurrent = () =>
      current === client.value &&
      attempt === focusAttempt &&
      projects.activeProjectId === projectId;
    try {
      const result = await current.focusProject(projectId);
      if (!result.success && isCurrent()) {
        projects.recoveryError =
          result.error_detail || result.error || i18n.global.t("agentEntity.failed");
      }
    } catch (err) {
      if (isCurrent()) projects.recoveryError = err instanceof Error ? err.message : String(err);
    } finally {
      // 补读可能错过的实例事件，部分失败也要展示已成功拉起的 Agent。
      if (isCurrent() && connection.state === "connected") {
        void current.listAgents(projectId).catch(() => undefined);
      }
    }
  }

  function switchProject(projectId: string | null) {
    projects.setActiveProject(projectId);
    if (projectId) void focusProject(projectId);
  }

  function selectAgent(target: AgentTarget | null) {
    agents.selectAgent(target);
  }

  // ── Manifest: Ability ──

  async function listManifestAbilities(namespace?: string | null) {
    const result = await withClient((c) => c.listManifestAbilities(namespace));
    if (result?.success) {
      const abilities = extractAbilityList(result.data);
      if (abilities) manifests.setAbilities(abilities);
    }
    return result;
  }

  async function getAbility(fullName: string) {
    const result = await withClient((c) => c.getAbility(fullName));
    // 详情是嵌套 Manifest，不可直接写入列表摘要 store。
    return result;
  }

  async function putAbility(fullName: string, content: string, overwrite?: boolean) {
    const result = await withClient((c) => c.putAbility(fullName, content, overwrite));
    // 保存返回嵌套 Manifest；列表由调用方重新请求摘要，不能直接写入列表 store。
    return result;
  }

  async function deleteAbility(fullName: string) {
    const result = await withClient((c) => c.deleteAbility(fullName));
    if (result?.success) manifests.removeAbility(fullName);
    return result;
  }

  // ── Manifest: Agent ──

  function agentSummary(fullName: string, data: unknown): AgentManifestInfo {
    const { manifest } = data as {
      manifest: {
        metadata: Pick<AgentManifestInfo, "namespace" | "name" | "title" | "description" | "tags">;
        model: { endpoint_name: string };
        system_prompt: string;
        abilities: { ref: string | null; type: string | null }[];
        max_iterations: number;
      };
    };
    return {
      full_name: fullName,
      ...manifest.metadata,
      endpoint_name: manifest.model.endpoint_name,
      system_prompt: manifest.system_prompt,
      ability_refs: manifest.abilities.map((ability) => ability.ref || ability.type || ""),
      max_iterations: manifest.max_iterations,
    };
  }

  async function listManifestAgents(namespace?: string | null) {
    manifests.agentsLoading = true;
    try {
      const result = await withClient((c) => c.listManifestAgents(namespace));
      if (result?.success) {
        const agents = extractAgentList(result.data);
        if (agents) {
          // 兼容列表只返回 full_name 的条目，从已有详情接口重建摘要。
          const summaries = await Promise.all(
            agents.map(async (agent) => {
              if (agent.namespace) return agent;
              const detail = await withClient((c) => c.getAgent(agent.full_name));
              if (!detail?.success)
                throw new Error(detail?.error || i18n.global.t("config.agent.loadFailed"));
              return agentSummary(agent.full_name, detail.data);
            }),
          );
          manifests.setAgents(summaries);
        }
      }
      return result;
    } finally {
      manifests.agentsLoading = false;
    }
  }

  async function getAgent(fullName: string) {
    const result = await withClient((c) => c.getAgent(fullName));
    if (result?.success) {
      manifests.upsertAgent(agentSummary(fullName, result.data));
    }
    return result;
  }

  async function putAgent(fullName: string, content: string, overwrite?: boolean) {
    const result = await withClient((c) => c.putAgent(fullName, content, overwrite));
    if (result?.success) {
      manifests.upsertAgent(agentSummary(fullName, result.data));
    }
    return result;
  }

  async function deleteAgent(fullName: string) {
    const result = await withClient((c) => c.deleteAgent(fullName));
    if (result?.success) manifests.removeAgent(fullName);
    return result;
  }

  // ── Manifest: Utility ──

  async function resolveAgent(agentFullName: string, runtimeName?: string | null) {
    return withClient((c) => c.resolveAgent(agentFullName, runtimeName));
  }

  async function validateManifest(content: string, manifestType: string) {
    manifests.setValidating(true);
    manifests.setValidationResult(null);
    const result = await (async () => {
      try {
        return await withClient((c) => c.validateManifest(content, manifestType));
      } finally {
        manifests.setValidating(false);
      }
    })();
    if (result?.success) {
      const data = result.data as { valid: boolean; errors: string[] };
      const vr = extractValidationResult({ is_valid: data.valid, errors: data.errors });
      if (vr) {
        manifests.setValidationResult(vr);
      }
    } else if (result && !result.success) {
      manifests.setValidationResult({
        is_valid: false,
        errors: [result.error ?? i18n.global.t("common.validationFailed")],
      });
    }
    return result;
  }

  return {
    client,
    connection,
    agents,
    actionChains,
    hitl,
    chat,
    changes,
    manifests,
    rooms,
    projects,
    error,
    connect,
    disconnect,
    autoConnect,
    sendMessage,
    sendAgentMessage,
    getAgentInfo,
    registerAbility,
    sendHitlResponse,
    rememberShellCommand,
    listShellAllow,
    deleteShellAllow,
    spawnAgent,
    terminateAgent,
    turnAbort,
    turnRollback,
    loadRollbackPreview,
    agentCompactContext,
    agentReset,
    roomSend,
    listRooms,
    createRoom,
    updateRoom,
    archiveRoom,
    restoreRoom,
    deleteRoom,
    joinRoom,
    leaveRoom,
    loadTranscript,
    loadOlder,
    loadHistoryGap,
    rememberRoomHistory,
    refreshRoom,
    archiveRoomHistory,
    checkRoomDeliveryRetry,
    changeRoomDelivery,
    loadTurnDetail,
    loadRecoveryBranch,
    listProjects,
    createProject,
    updateProject,
    archiveProject,
    restoreProject,
    deleteProject,
    listAgents,
    listSessions,
    createSession,
    activateSession,
    archiveSession,
    deleteSession,
    listBranches,
    createBranch,
    activateBranch,
    archiveBranch,
    deleteBranch,
    switchRoom,
    switchProject,
    selectAgent,
    listManifestAbilities,
    getAbility,
    putAbility,
    deleteAbility,
    listManifestAgents,
    getAgent,
    putAgent,
    deleteAgent,
    resolveAgent,
    validateManifest,
  };
}
