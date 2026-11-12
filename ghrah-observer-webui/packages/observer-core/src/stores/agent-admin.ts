// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import type { AgentAdminView, AgentSummaryView } from "@ghrah/protocol";
import { defineStore } from "pinia";
import { ref, triggerRef } from "vue";

import { agentControlClient } from "../agent-client.js";
import { classifyHttpFailure, type FailureKind } from "../failure-kind.js";

export function agentAdminKey(projectId: string, agentId: string): string {
  return `${projectId}:${agentId}`;
}

/** 一个项目的 Agent 列表快照。来自 REST，不与 WS 运行态合并。 */
export interface AgentListRecord {
  projectId: string;
  agents: AgentSummaryView[];
  loading: boolean;
  stale: boolean;
  failed: boolean;
  failureKind: FailureKind | null;
  errorMessage: string | null;
  loadedAt: number | null;
}

/** 一个 Agent 的权威详情。能力摘要缺失时仍算读取成功。 */
export interface AgentDetailRecord {
  projectId: string;
  agentId: string;
  view: AgentAdminView | null;
  loading: boolean;
  stale: boolean;
  failed: boolean;
  failureKind: FailureKind | null;
  errorMessage: string | null;
  loadedAt: number | null;
}

function blankList(projectId: string): AgentListRecord {
  return {
    projectId,
    agents: [],
    loading: false,
    stale: false,
    failed: false,
    failureKind: null,
    errorMessage: null,
    loadedAt: null,
  };
}

function blankDetail(projectId: string, agentId: string): AgentDetailRecord {
  return {
    projectId,
    agentId,
    view: null,
    loading: false,
    stale: false,
    failed: false,
    failureKind: null,
    errorMessage: null,
    loadedAt: null,
  };
}

function errorText(error: unknown): string {
  return error instanceof Error && error.message ? error.message : "request failed";
}

function listFlightKey(projectId: string): string {
  return `list\0${projectId}`;
}

function detailFlightKey(projectId: string, agentId: string): string {
  return `detail\0${agentAdminKey(projectId, agentId)}`;
}

export const useAgentAdminStore = defineStore("ghrah-agent-admin", () => {
  const lists = ref(new Map<string, AgentListRecord>());
  const details = ref(new Map<string, AgentDetailRecord>());
  const inflight = new Map<string, Promise<void>>();
  const queued = new Set<string>();
  const generation = new Map<string, number>();

  function publishLists() {
    triggerRef(lists);
  }

  function publishDetails() {
    triggerRef(details);
  }

  function listRecord(projectId: string): AgentListRecord | null {
    return lists.value.get(projectId) ?? null;
  }

  function detailRecord(projectId: string, agentId: string): AgentDetailRecord | null {
    return details.value.get(agentAdminKey(projectId, agentId)) ?? null;
  }

  function ensureList(projectId: string): AgentListRecord {
    const existing = lists.value.get(projectId);
    if (existing) return existing;
    const created = blankList(projectId);
    lists.value.set(projectId, created);
    return created;
  }

  function ensureDetail(projectId: string, agentId: string): AgentDetailRecord {
    const key = agentAdminKey(projectId, agentId);
    const existing = details.value.get(key);
    if (existing) return existing;
    const created = blankDetail(projectId, agentId);
    details.value.set(key, created);
    return created;
  }

  function bump(key: string) {
    generation.set(key, (generation.get(key) ?? 0) + 1);
  }

  /**
   * 同一键只保留一个在途读取。
   * 途中再来的调用合并成一次排队，当前读取结束后再读一轮。
   */
  async function loadKeyed(key: string, read: (current: number) => Promise<void>): Promise<void> {
    const pending = inflight.get(key);
    if (pending) {
      queued.add(key);
      await pending;
      if (!queued.delete(key)) return;
    }
    const current = (generation.get(key) ?? 0) + 1;
    generation.set(key, current);
    const task = read(current);
    inflight.set(key, task);
    try {
      await task;
    } finally {
      if (inflight.get(key) === task) inflight.delete(key);
    }
  }

  function loadList(projectId: string): Promise<void> {
    return loadKeyed(listFlightKey(projectId), (current) => readList(projectId, current));
  }

  function loadDetail(projectId: string, agentId: string): Promise<void> {
    return loadKeyed(detailFlightKey(projectId, agentId), (current) =>
      readDetail(projectId, agentId, current),
    );
  }

  async function readList(projectId: string, current: number): Promise<void> {
    const key = listFlightKey(projectId);
    const entry = ensureList(projectId);
    entry.loading = true;
    entry.failed = false;
    entry.failureKind = null;
    entry.errorMessage = null;
    publishLists();
    try {
      const view = await agentControlClient(projectId).list();
      if (generation.get(key) !== current) return;
      entry.agents = view.agents;
      entry.failed = false;
      entry.failureKind = null;
      entry.errorMessage = null;
      entry.stale = false;
      entry.loadedAt = Date.now();
    } catch (error) {
      if (generation.get(key) !== current) return;
      entry.failed = true;
      entry.failureKind = classifyHttpFailure(error);
      entry.errorMessage = errorText(error);
    } finally {
      if (generation.get(key) === current) entry.loading = false;
      publishLists();
    }
  }

  async function readDetail(projectId: string, agentId: string, current: number): Promise<void> {
    const key = detailFlightKey(projectId, agentId);
    const entry = ensureDetail(projectId, agentId);
    entry.loading = true;
    entry.failed = false;
    entry.failureKind = null;
    entry.errorMessage = null;
    publishDetails();
    try {
      const view = await agentControlClient(projectId).agent(agentId);
      if (generation.get(key) !== current) return;
      entry.view = view;
      entry.failed = false;
      entry.failureKind = null;
      entry.errorMessage = null;
      entry.stale = false;
      entry.loadedAt = Date.now();
    } catch (error) {
      if (generation.get(key) !== current) return;
      entry.failed = true;
      entry.failureKind = classifyHttpFailure(error);
      entry.errorMessage = errorText(error);
    } finally {
      if (generation.get(key) === current) entry.loading = false;
      publishDetails();
    }
  }

  /** 只标记已成功读取的列表。未读过的项目不造空记录。 */
  function markListStale(projectId: string) {
    const entry = lists.value.get(projectId);
    if (!entry || entry.loadedAt === null) return;
    entry.stale = true;
    publishLists();
  }

  /** 只标记已成功读取的详情。未读过的 Agent 不造空记录。 */
  function markDetailStale(projectId: string, agentId: string) {
    const entry = details.value.get(agentAdminKey(projectId, agentId));
    if (!entry || entry.loadedAt === null) return;
    entry.stale = true;
    publishDetails();
  }

  /** 丢掉一个 Agent 的详情，并让在途读取作废。不删除项目列表。 */
  function clearAgent(projectId: string, agentId: string) {
    bump(detailFlightKey(projectId, agentId));
    details.value.delete(agentAdminKey(projectId, agentId));
    publishDetails();
  }

  /** 丢掉一个项目的列表和全部详情，并让在途读取作废。 */
  function clearProject(projectId: string) {
    bump(listFlightKey(projectId));
    lists.value.delete(projectId);
    for (const entry of [...details.value.values()]) {
      if (entry.projectId !== projectId) continue;
      bump(detailFlightKey(entry.projectId, entry.agentId));
      details.value.delete(agentAdminKey(entry.projectId, entry.agentId));
    }
    publishLists();
    publishDetails();
  }

  return {
    lists,
    details,
    listRecord,
    detailRecord,
    loadList,
    loadDetail,
    markListStale,
    markDetailStale,
    clearAgent,
    clearProject,
  };
});
