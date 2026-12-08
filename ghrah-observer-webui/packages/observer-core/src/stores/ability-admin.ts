// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import type {
  AbilityAdminView,
  AbilityChangeView,
  AbilityGrantView,
  AbilityPackageGroupsView,
  AbilityTreeView,
  BindToolRequest,
  GrantAbilityRequest,
  MemberAxes,
  SkillReadScope,
} from "@ghrah/protocol";
import { defineStore } from "pinia";
import { ref, toRaw, triggerRef } from "vue";

import { abilityControlClient } from "../ability-client.js";
import { AbilityConflictError } from "../ability-control.js";
import { HttpError } from "../http.js";
import { useAbilityPackagesStore } from "./ability-packages.js";

export function abilityAdminKey(projectId: string, agentId: string): string {
  return `${projectId}:${agentId}`;
}

export interface AbilityAdminRecord {
  projectId: string;
  agentId: string;
  tree: AbilityTreeView | null;
  admin: AbilityAdminView | null;
  groups: AbilityPackageGroupsView | null;
  groupsLoading: boolean;
  groupsFailed: boolean;
  groupsError: string | null;
  groupsErrorCode: string | null;
  groupsLoadedAt: number | null;
  changes: AbilityChangeView[];
  nextAfterSeq: number;
  hasMore: boolean;
  revision: number | null;
  loading: boolean;
  stale: boolean;
  failed: boolean;
  conflict: boolean;
  errorMessage: string | null;
  errorCode: string | null;
  /** 缓存只含管理面快照（列表预取），尚未读 tree/changes；打开详情时要补读。 */
  partial: boolean;
  loadedAt: number | null;
}

export interface AbilityFocus {
  projectId: string;
  agentId: string;
}

const PAGE_LIMIT = 50;
/** 列表预取一次最多覆盖的 Agent 数；超出部分等用户点开再读。 */
const PREFETCH_LIMIT = 20;
/** 预取的并发上限，避免一次打开面板打满管理面。 */
const PREFETCH_CONCURRENCY = 3;

function blank(projectId: string, agentId: string): AbilityAdminRecord {
  return {
    projectId,
    agentId,
    tree: null,
    admin: null,
    groups: null,
    groupsLoading: false,
    groupsFailed: false,
    groupsError: null,
    groupsErrorCode: null,
    groupsLoadedAt: null,
    changes: [],
    nextAfterSeq: 0,
    hasMore: false,
    revision: null,
    loading: false,
    stale: false,
    failed: false,
    conflict: false,
    errorMessage: null,
    errorCode: null,
    partial: false,
    loadedAt: null,
  };
}

function errorText(error: unknown): string {
  return error instanceof Error && error.message ? error.message : "request failed";
}

function errorCode(error: unknown): string | null {
  if (!(error instanceof HttpError)) return null;
  return error.status === 0 ? "network" : (error.code ?? null);
}

const OPERATION_KEY = /^[a-z][a-z0-9_-]{0,63}$/;
const OPERATION_ADDRESS = /^operations\/([a-z][a-z0-9_-]{0,63})$/;
const CONTENT_ADDRESS =
  /^skill\/([a-z][a-z0-9_-]{0,63})(?:\/(assets|references|scripts)\/([a-z][a-z0-9_-]{0,63}))?$/;

function operationKey(member: string): string | null {
  if (OPERATION_KEY.test(member)) return member;
  return OPERATION_ADDRESS.exec(member)?.[1] ?? null;
}

/** 把授权视图里的成员收成可提交的 Operation 键。带前缀的地址只取键。 */
export function grantOperationKeys(members: readonly string[]): string[] {
  const keys: string[] = [];
  for (const member of members) {
    const key = operationKey(member);
    if (key && !keys.includes(key)) keys.push(key);
  }
  return keys;
}

function skillsFromContent(content: readonly string[]): SkillReadScope[] {
  const scopes = new Map<
    string,
    { body: boolean; assets: string[]; references: string[]; scripts: string[] }
  >();
  for (const item of content) {
    const match = CONTENT_ADDRESS.exec(item);
    if (!match?.[1]) continue;
    const scope = scopes.get(match[1]) ?? { body: false, assets: [], references: [], scripts: [] };
    const role = match[2];
    if (!role) scope.body = true;
    else if (match[3] && (role === "assets" || role === "references" || role === "scripts")) {
      scope[role].push(match[3]);
    }
    scopes.set(match[1], scope);
  }
  return [...scopes.entries()].map(([key, scope]) => ({
    key,
    body: scope.body,
    assets: scope.assets,
    references: scope.references,
    scripts: scope.scripts,
  }));
}

/** 用当前授权的实例、根路径和所选成员组装整条替换请求。 */
export function replacementGrant(
  grant: AbilityGrantView,
  expectedRevision: number,
  selection: {
    members: readonly string[];
    axes: readonly MemberAxes[];
    skills?: readonly string[];
  },
): GrantAbilityRequest {
  const members = grantOperationKeys(selection.members);
  const allowed = new Set(members.map((key) => `operations/${key}`));
  const existing = skillsFromContent(grant.content);
  const skills =
    selection.skills?.map(
      (key) =>
        existing.find((skill) => skill.key === key) ?? {
          key,
          body: true,
          assets: null,
          references: null,
          scripts: null,
        },
    ) ?? existing;
  return {
    alias: grant.alias,
    instance_id: grant.instance_id,
    members,
    allowed_roots: [...grant.roots],
    skill: null,
    skills,
    whole_container: false,
    axes: selection.axes.filter(
      (axis) =>
        allowed.has(axis.member) ||
        skills.some(
          ({ key }) => axis.member === `skill/${key}` || axis.member.startsWith(`skill/${key}/`),
        ),
    ),
    policy: null,
    expected_revision: expectedRevision,
  };
}

export const useAbilityAdminStore = defineStore("ghrah-ability-admin", () => {
  const records = ref(new Map<string, AbilityAdminRecord>());
  const visible = ref(new Set<string>());
  const focus = ref<AbilityFocus | null>(null);
  const inflight = new Map<string, Promise<void>>();
  const groupRequests = new Map<string, { task: Promise<void>; invalidated: boolean }>();
  const queued = new Set<string>();
  const generation = new Map<string, number>();
  /** 预取批次串行队列，保证跨批次的全局并发上限。 */
  let prefetchChain: Promise<void> = Promise.resolve();

  function record(projectId: string, agentId: string): AbilityAdminRecord | null {
    return records.value.get(abilityAdminKey(projectId, agentId)) ?? null;
  }

  function publish() {
    triggerRef(records);
  }

  function ensure(projectId: string, agentId: string): AbilityAdminRecord {
    const key = abilityAdminKey(projectId, agentId);
    const existing = records.value.get(key);
    if (existing) return existing;
    const created = blank(projectId, agentId);
    records.value.set(key, created);
    return created;
  }

  function focusAgent(projectId: string, agentId: string) {
    focus.value = { projectId, agentId };
  }

  function setVisible(
    projectId: string,
    agentId: string,
    shown: boolean,
  ): Promise<void> | undefined {
    const key = abilityAdminKey(projectId, agentId);
    const next = new Set(visible.value);
    if (shown) next.add(key);
    else next.delete(key);
    visible.value = next;
    if (!shown) return undefined;
    const entry = records.value.get(key);
    if (!entry || entry.stale || entry.loadedAt === null || entry.partial)
      return load(projectId, agentId);
    return undefined;
  }

  async function load(projectId: string, agentId: string): Promise<void> {
    const key = abilityAdminKey(projectId, agentId);
    const pending = inflight.get(key);
    if (pending) {
      queued.add(key);
      await pending;
      if (!queued.delete(key)) return;
    }
    const current = (generation.get(key) ?? 0) + 1;
    generation.set(key, current);
    const task = read(projectId, agentId, key, current);
    inflight.set(key, task);
    try {
      await task;
    } finally {
      if (inflight.get(key) === task) inflight.delete(key);
    }
  }

  function invalidateGroups(entry: AbilityAdminRecord): void {
    const request = groupRequests.get(abilityAdminKey(entry.projectId, entry.agentId));
    if (request) request.invalidated = true;
    entry.groups = null;
    entry.groupsLoadedAt = null;
    entry.groupsFailed = false;
    entry.groupsError = null;
    entry.groupsErrorCode = null;
  }

  function loadGroups(projectId: string, agentId: string, refresh = false): Promise<void> {
    if (useAbilityPackagesStore().status?.features.packages_read !== true) {
      return Promise.resolve();
    }
    const key = abilityAdminKey(projectId, agentId);
    const entry = ensure(projectId, agentId);
    if (refresh) invalidateGroups(entry);

    const pending = groupRequests.get(key);
    if (pending) {
      return pending.invalidated
        ? pending.task.then(() =>
            toRaw(record(projectId, agentId)) === toRaw(entry)
              ? loadGroups(projectId, agentId)
              : undefined,
          )
        : pending.task;
    }
    if (entry.groupsLoadedAt !== null) return Promise.resolve();

    entry.groupsLoading = true;
    entry.groupsFailed = false;
    entry.groupsError = null;
    entry.groupsErrorCode = null;
    const request = {
      invalidated: false,
      task: Promise.resolve().then(async () => {
        try {
          const groups = await abilityControlClient(projectId).agentPackageGroups(agentId);
          if (request.invalidated) return;
          entry.groups = groups;
          entry.groupsLoadedAt = Date.now();
        } catch (error) {
          if (request.invalidated) return;
          entry.groupsFailed = true;
          entry.groupsError = errorText(error);
          entry.groupsErrorCode = errorCode(error);
        } finally {
          groupRequests.delete(key);
          entry.groupsLoading = false;
          publish();
        }
      }),
    };
    groupRequests.set(key, request);
    publish();
    return request.task;
  }

  /**
   * 预取列表可见 Agent 的管理面视图。
   *
   * - 去重保序，只取前 {@link PREFETCH_LIMIT} 个；
   * - 跳过已加载（`loadedAt !== null`）与正在读取/写入（`loading`/`inflight`/排队）的记录；
   * - 只读 `admin`，不读 tree/changes，避免把列表预取变成整棵能力树的重读；
   * - 与 {@link load} 共用 `inflight`/`generation`：单飞，且在途结果作废规则一致；
   * - 批次之间串行、批内 {@link PREFETCH_CONCURRENCY} 个 worker，全局并发不超过该值。
   */
  function prefetch(projectId: string, agentIds: readonly string[]): Promise<void> {
    const run = prefetchChain.then(() => prefetchBatch(projectId, agentIds));
    prefetchChain = run.then(
      () => undefined,
      () => undefined,
    );
    return run;
  }

  async function prefetchBatch(projectId: string, agentIds: readonly string[]): Promise<void> {
    const seen = new Set<string>();
    const batch: string[] = [];
    for (const agentId of agentIds) {
      if (!agentId || seen.has(agentId)) continue;
      seen.add(agentId);
      batch.push(agentId);
      if (batch.length === PREFETCH_LIMIT) break;
    }
    const targets = batch.filter((agentId) => {
      const key = abilityAdminKey(projectId, agentId);
      if (inflight.has(key) || queued.has(key)) return false;
      const entry = records.value.get(key);
      return !entry || (entry.loadedAt === null && !entry.loading);
    });
    let cursor = 0;
    const worker = async (): Promise<void> => {
      while (cursor < targets.length) {
        const agentId = targets[cursor];
        cursor += 1;
        if (agentId) await prefetchOne(projectId, agentId);
      }
    };
    await Promise.all(
      Array.from({ length: Math.min(PREFETCH_CONCURRENCY, targets.length) }, worker),
    );
  }

  async function prefetchOne(projectId: string, agentId: string): Promise<void> {
    const key = abilityAdminKey(projectId, agentId);
    if (inflight.has(key) || queued.has(key)) return;
    const existing = records.value.get(key);
    if (existing && (existing.loadedAt !== null || existing.loading)) return;
    const current = (generation.get(key) ?? 0) + 1;
    generation.set(key, current);
    const task = readAdminOnly(projectId, agentId, key, current);
    inflight.set(key, task);
    try {
      await task;
    } finally {
      if (inflight.get(key) === task) inflight.delete(key);
    }
  }

  async function readAdminOnly(
    projectId: string,
    agentId: string,
    key: string,
    current: number,
  ): Promise<void> {
    const entry = ensure(projectId, agentId);
    entry.loading = true;
    entry.failed = false;
    entry.errorMessage = null;
    entry.errorCode = null;
    publish();
    try {
      const view = await abilityControlClient(projectId).admin(agentId);
      if (generation.get(key) !== current) return;
      entry.admin = view;
      entry.revision = view.revision;
      entry.stale = false;
      entry.partial = true;
      entry.loadedAt = Date.now();
    } catch (error) {
      if (generation.get(key) !== current) return;
      entry.failed = true;
      entry.errorMessage = errorText(error);
      entry.errorCode = errorCode(error);
    } finally {
      if (generation.get(key) === current) entry.loading = false;
      publish();
    }
  }

  async function read(
    projectId: string,
    agentId: string,
    key: string,
    current: number,
  ): Promise<void> {
    const entry = ensure(projectId, agentId);
    entry.loading = true;
    entry.failed = false;
    entry.errorMessage = null;
    entry.errorCode = null;
    publish();
    try {
      const client = abilityControlClient(projectId);
      const [treeResult, adminResult, changesResult] = await Promise.allSettled([
        client.tree(agentId),
        client.admin(agentId),
        client.changes(agentId, { limit: PAGE_LIMIT }),
      ]);
      if (generation.get(key) !== current) return;
      if (treeResult.status === "fulfilled") entry.tree = treeResult.value;
      if (changesResult.status === "fulfilled") {
        entry.changes = changesResult.value.changes.filter((change) => change.agent === agentId);
        entry.nextAfterSeq = changesResult.value.next_after_seq;
        entry.hasMore = changesResult.value.has_more;
      }
      if (adminResult.status === "rejected") {
        entry.failed = true;
        entry.errorMessage = errorText(adminResult.reason);
        entry.errorCode = errorCode(adminResult.reason);
        return;
      }
      entry.admin = adminResult.value;
      entry.revision = adminResult.value.revision;
      entry.stale = false;
      entry.conflict = false;
      entry.partial = false;
      entry.loadedAt = Date.now();
    } catch (error) {
      if (generation.get(key) !== current) return;
      entry.failed = true;
      entry.errorMessage = errorText(error);
      entry.errorCode = errorCode(error);
    } finally {
      if (generation.get(key) === current) entry.loading = false;
      publish();
    }
  }

  async function loadMore(projectId: string, agentId: string): Promise<void> {
    const entry = record(projectId, agentId);
    if (!entry || !entry.hasMore || entry.loading) return;
    entry.loading = true;
    publish();
    try {
      const page = await abilityControlClient(projectId).changes(agentId, {
        afterSeq: entry.nextAfterSeq,
        limit: PAGE_LIMIT,
      });
      const seen = new Set(entry.changes.map((change) => change.seq));
      for (const change of page.changes) {
        if (change.agent === agentId && !seen.has(change.seq)) entry.changes.push(change);
      }
      entry.nextAfterSeq = page.next_after_seq;
      entry.hasMore = page.has_more;
    } catch (error) {
      entry.failed = true;
      entry.errorMessage = errorText(error);
      entry.errorCode = errorCode(error);
    } finally {
      entry.loading = false;
      publish();
    }
  }

  async function settleWrite(
    projectId: string,
    agentId: string,
    action: () => Promise<{ view: AbilityTreeView | null; revision: number }>,
  ): Promise<boolean> {
    const entry = record(projectId, agentId);
    if (!entry || entry.revision === null || entry.loading) return false;
    entry.loading = true;
    entry.failed = false;
    entry.errorMessage = null;
    entry.errorCode = null;
    publish();
    try {
      const result = await action();
      entry.conflict = false;
      entry.revision = result.revision;
      if (result.view) entry.tree = result.view;
      invalidateGroups(entry);
      publish();
    } catch (error) {
      if (error instanceof AbilityConflictError) {
        entry.conflict = true;
        entry.failed = false;
        if (error.revision !== undefined) entry.revision = error.revision;
        if (error.view) entry.tree = error.view;
        entry.errorMessage = error.message;
        entry.loading = false;
        publish();
        return false;
      }
      entry.failed = true;
      entry.errorMessage = errorText(error);
      entry.errorCode = errorCode(error);
      entry.loading = false;
      publish();
      return false;
    }
    await load(projectId, agentId);
    return true;
  }

  async function createGrant(projectId: string, agentId: string, request: GrantAbilityRequest) {
    const entry = record(projectId, agentId);
    if (
      !entry?.admin ||
      entry.loading ||
      entry.admin.revision !== request.expected_revision ||
      entry.revision !== request.expected_revision ||
      entry.admin.grants.some(
        (grant) => grant.alias === request.alias || grant.instance_id === request.instance_id,
      )
    ) {
      return "unavailable";
    }

    if (await replaceGrant(projectId, agentId, request)) {
      if (record(projectId, agentId) === entry) await loadGroups(projectId, agentId);
      return "saved";
    }
    if (entry.conflict && record(projectId, agentId) === entry) {
      await Promise.all([load(projectId, agentId), loadGroups(projectId, agentId, true)]);
      return "conflict";
    }
    return "failed";
  }

  function replaceGrant(
    projectId: string,
    agentId: string,
    request: GrantAbilityRequest,
  ): Promise<boolean> {
    return settleWrite(projectId, agentId, () =>
      abilityControlClient(projectId).putGrant(agentId, request),
    );
  }

  function revokeGrant(projectId: string, agentId: string, alias: string): Promise<boolean> {
    const revision = record(projectId, agentId)?.revision;
    if (revision === null || revision === undefined) return Promise.resolve(false);
    return settleWrite(projectId, agentId, () =>
      abilityControlClient(projectId).revokeGrant(agentId, {
        alias,
        expected_revision: revision,
        members: null,
      }),
    );
  }

  function bindTool(
    projectId: string,
    agentId: string,
    request: BindToolRequest,
  ): Promise<boolean> {
    return settleWrite(projectId, agentId, () =>
      abilityControlClient(projectId).bindTool(agentId, request),
    );
  }

  function unbindTool(projectId: string, agentId: string, toolName: string): Promise<boolean> {
    const revision = record(projectId, agentId)?.revision;
    if (revision === null || revision === undefined) return Promise.resolve(false);
    return settleWrite(projectId, agentId, () =>
      abilityControlClient(projectId).unbindTool(agentId, {
        tool_name: toolName,
        expected_revision: revision,
      }),
    );
  }

  async function markStale(projectId: string, agentId: string): Promise<void> {
    if (!projectId || !agentId) return;
    const entry = ensure(projectId, agentId);
    entry.stale = true;
    invalidateGroups(entry);
    publish();
    if (visible.value.has(abilityAdminKey(projectId, agentId))) await load(projectId, agentId);
  }

  function markGroupsStale(): void {
    for (const entry of records.value.values()) invalidateGroups(entry);
    publish();
  }

  async function reloadVisible(): Promise<void> {
    for (const entry of records.value.values()) {
      entry.stale = true;
      invalidateGroups(entry);
    }
    publish();
    await Promise.all(
      [...visible.value].map((key) => {
        const entry = records.value.get(key);
        return entry ? load(entry.projectId, entry.agentId) : Promise.resolve();
      }),
    );
  }

  /** 丢掉一个 Agent 的缓存；递增代际让在途读取结果作废。 */
  function clearAgent(projectId: string, agentId: string) {
    const key = abilityAdminKey(projectId, agentId);
    generation.set(key, (generation.get(key) ?? 0) + 1);
    const entry = records.value.get(key);
    if (entry) invalidateGroups(entry);
    records.value.delete(key);
    if (visible.value.has(key)) {
      visible.value = new Set([...visible.value].filter((item) => item !== key));
    }
    if (focus.value?.projectId === projectId && focus.value.agentId === agentId) {
      focus.value = null;
    }
    publish();
  }

  function clearProject(projectId: string) {
    for (const [key, entry] of records.value) {
      if (entry.projectId !== projectId) continue;
      invalidateGroups(entry);
      records.value.delete(key);
      visible.value = new Set([...visible.value].filter((item) => item !== key));
    }
    if (focus.value?.projectId === projectId) focus.value = null;
    publish();
  }

  return {
    records,
    visible,
    focus,
    record,
    focusAgent,
    setVisible,
    load,
    loadGroups,
    prefetch,
    loadMore,
    createGrant,
    replaceGrant,
    revokeGrant,
    bindTool,
    unbindTool,
    markStale,
    markGroupsStale,
    reloadVisible,
    clearAgent,
    clearProject,
  };
});
