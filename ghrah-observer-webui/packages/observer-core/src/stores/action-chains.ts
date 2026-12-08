// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import {
  type ActionChainUpdatedPayload,
  type ActionNode,
  BranchInfoPayloadSchema,
  ChainHistoryResultPayloadSchema,
  SessionInfoPayloadSchema,
} from "@ghrah/protocol";
import { defineStore } from "pinia";
import { ref } from "vue";
import type { ObserverClient } from "../client.js";
import {
  type AgentTarget,
  agentKey,
  type ChainTarget,
  chainKey,
  hasCompleteChainTarget,
  sameAgent,
  type SessionTarget,
} from "../scope.js";
import { useBranchesStore } from "./branches.js";
import { useSessionsStore } from "./sessions.js";

type ChainReader = Pick<ObserverClient, "agent" | "getChainHistory">;
interface ReadEntry {
  target: AgentTarget | ChainTarget;
  pending?: Promise<boolean>;
}

export interface ActionChainProjection {
  target: ChainTarget;
  nodes: ActionNode[];
}

export interface ProjectionDiagnostic {
  reason: "incomplete_chain_target";
  eventType: "action_chain_updated";
  projectId: string;
  agentId: string;
  agentName: string;
  sessionId: string;
  branchId: string;
  nodeId: string;
}

const MAX_DIAGNOSTICS = 50;

export const useActionChainsStore = defineStore("ghrah-action-chains", () => {
  const chains = ref<Map<string, ActionChainProjection>>(new Map());
  const diagnostics = ref<ProjectionDiagnostic[]>([]);
  const reads = new Map<string, ReadEntry>();
  let reader: ChainReader | undefined;

  function bindReader(client: ChainReader) {
    reads.clear();
    reader = client;
    return () => {
      if (reader !== client) return;
      reader = undefined;
      reads.clear();
    };
  }

  /** 丢弃读取快照的有效标记，保留屏幕上已有的投影。 */
  function invalidateReads(target?: AgentTarget) {
    if (!target) reads.clear();
    else {
      for (const [key, entry] of reads) {
        if (sameAgent(entry.target, target)) reads.delete(key);
      }
    }
  }

  function invalidateCatalog(target: AgentTarget) {
    reads.delete(agentKey(target));
  }

  async function readOnce(
    key: string,
    target: ReadEntry["target"],
    refresh: boolean,
    fetch: (client: ChainReader, current: () => boolean) => Promise<void>,
  ): Promise<boolean> {
    const client = reader;
    if (!client) return false;
    const cached = reads.get(key);
    if (cached?.pending) return cached.pending;
    if (cached && !refresh) return true;

    const entry: ReadEntry = { target };
    reads.set(key, entry);
    const current = () => reads.get(key) === entry;
    entry.pending = (async () => {
      try {
        await fetch(client, current);
        return current();
      } catch (error) {
        if (!current()) return false;
        reads.delete(key);
        throw error;
      } finally {
        entry.pending = undefined;
      }
    })();
    return entry.pending;
  }

  function readCatalog(target: AgentTarget, refresh = false): Promise<boolean> {
    const sessions = useSessionsStore();
    const branches = useBranchesStore();
    return readOnce(agentKey(target), target, refresh, async (client, current) => {
      const previous = sessions.sessionsForAgent(target);
      const sessionBaseline = sessions.captureBaseline(target);
      const branchBaselines = new Map(
        previous.map(({ target: session }) => [
          session.sessionId,
          branches.captureBaseline(session),
        ]),
      );
      const result = await client.agent(target.projectId, target.agentId).context.listSessions();
      if (!current()) return;
      const sessionList = SessionInfoPayloadSchema.array().parse(result.sessions);
      const branchList = BranchInfoPayloadSchema.array().parse(result.branches);
      const activeSessionId = result.active_session_id;
      if (activeSessionId !== null && typeof activeSessionId !== "string") {
        throw new Error("chain_catalog_mismatch");
      }
      sessions.replaceAgentSessions(target, sessionList, {
        explicitActiveSessionId: activeSessionId || null,
        baseline: sessionBaseline,
      });
      for (const { target: oldSession } of previous) {
        if (sessions.getSession(oldSession)) continue;
        branches.clearSession(oldSession);
        clearSession(oldSession);
      }
      for (const info of sessionList) {
        const session = { ...target, sessionId: info.session_id };
        const before = branches.branchesForSession(session);
        branches.replaceSessionBranches(
          session,
          branchList.filter((branch) => branch.session_id === info.session_id),
          {
            explicitActiveBranchId: info.active_branch_id || null,
            baseline: branchBaselines.get(info.session_id) ?? { entities: new Map(), active: 0 },
          },
        );
        for (const { target: oldBranch } of before) {
          if (!branches.getBranch(oldBranch)) clearChain(oldBranch);
        }
      }
    });
  }

  function readHistory(target: ChainTarget, refresh = false): Promise<boolean> {
    const branches = useBranchesStore();
    return readOnce(chainKey(target), target, refresh, async (client, current) => {
      const result = await client.getChainHistory(target);
      if (!current()) return;
      if (!result.success) throw new Error(result.error ?? "chain_history_failed");
      const history = ChainHistoryResultPayloadSchema.parse(result.data);
      if (
        history.project_id !== target.projectId ||
        history.agent_id !== target.agentId ||
        history.session_id !== target.sessionId ||
        history.branch_id !== target.branchId ||
        history.nodes.some((node) => !node.id || node.session_id !== target.sessionId) ||
        (!history.nodes.length && branches.getBranch(target)?.info.head_node_id)
      )
        throw new Error("chain_history_mismatch");
      mergeHistory(target, history.nodes as ActionNode[]);
    });
  }

  function reject(payload: ActionChainUpdatedPayload, node: ActionNode) {
    diagnostics.value = [
      ...diagnostics.value.slice(-(MAX_DIAGNOSTICS - 1)),
      {
        reason: "incomplete_chain_target",
        eventType: "action_chain_updated",
        projectId: payload.project_id,
        agentId: payload.agent_id,
        agentName: payload.agent_name,
        sessionId: node.session_id,
        branchId: node.created_on_branch_id,
        nodeId: node.id,
      },
    ];
  }

  function mergeNodes(target: ChainTarget, nodes: ActionNode[]) {
    const existing = chains.value.get(chainKey(target))?.nodes ?? [];
    const seen = new Set(existing.map((node) => node.id).filter(Boolean));
    const merged = [...existing];
    for (const node of nodes) {
      if (node.id && seen.has(node.id)) continue;
      if (node.id) seen.add(node.id);
      merged.push(node);
    }
    chains.value.set(chainKey(target), { target, nodes: merged });
  }

  function onActionChainUpdated(payload: ActionChainUpdatedPayload): boolean {
    const node = payload.node;
    if (!node) return false;
    const target: ChainTarget = {
      projectId: payload.project_id,
      agentId: payload.agent_id,
      agentName: payload.agent_name,
      sessionId: node.session_id,
      branchId: node.created_on_branch_id,
    };
    if (!hasCompleteChainTarget(target)) {
      reject(payload, node);
      return false;
    }
    mergeNodes(target, [node]);
    return true;
  }

  function setChain(target: ChainTarget, nodes: ActionNode[]) {
    if (!hasCompleteChainTarget(target)) return;
    const seen = new Set<string>();
    const snapshot = nodes.filter((node) => {
      if (!node.id) return true;
      if (seen.has(node.id)) return false;
      seen.add(node.id);
      return true;
    });
    chains.value.set(chainKey(target), { target, nodes: snapshot });
  }

  /** history 结果只合并不可变 node，不整体覆盖既有桶（抗乱序增量补齐）。 */
  function mergeHistory(target: ChainTarget, nodes: ActionNode[]) {
    if (!hasCompleteChainTarget(target)) return;
    mergeNodes(target, nodes);
  }

  function getChain(target: ChainTarget): ActionNode[] {
    return chains.value.get(chainKey(target))?.nodes ?? [];
  }

  function nodesForSession(target: SessionTarget): ActionNode[] {
    const collected: ActionNode[] = [];
    for (const chain of chains.value.values()) {
      if (
        chain.target.projectId === target.projectId &&
        chain.target.agentId === target.agentId &&
        chain.target.sessionId === target.sessionId
      ) {
        collected.push(...chain.nodes);
      }
    }
    return collected;
  }

  function clearChain(target: ChainTarget) {
    reads.delete(chainKey(target));
    chains.value.delete(chainKey(target));
  }

  function clearSession(target: SessionTarget) {
    for (const [key, entry] of reads) {
      if (
        sameAgent(entry.target, target) &&
        "sessionId" in entry.target &&
        entry.target.sessionId === target.sessionId
      )
        reads.delete(key);
    }
    chains.value = new Map(
      [...chains.value.entries()].filter(
        ([, chain]) =>
          chain.target.projectId !== target.projectId ||
          chain.target.agentId !== target.agentId ||
          chain.target.sessionId !== target.sessionId,
      ),
    );
  }

  function clearAgent(target: Pick<ChainTarget, "projectId" | "agentId">) {
    for (const [key, entry] of reads) {
      if (sameAgent(entry.target, target)) reads.delete(key);
    }
    chains.value = new Map(
      [...chains.value.entries()].filter(
        ([, chain]) =>
          chain.target.projectId !== target.projectId || chain.target.agentId !== target.agentId,
      ),
    );
  }

  function clearProject(projectId: string) {
    for (const [key, entry] of reads) {
      if (entry.target.projectId === projectId) reads.delete(key);
    }
    chains.value = new Map(
      [...chains.value.entries()].filter(([, chain]) => chain.target.projectId !== projectId),
    );
  }

  function clearAll() {
    reads.clear();
    chains.value = new Map();
    diagnostics.value = [];
  }

  return {
    chains,
    diagnostics,
    bindReader,
    invalidateReads,
    invalidateCatalog,
    readCatalog,
    readHistory,
    onActionChainUpdated,
    setChain,
    mergeHistory,
    getChain,
    nodesForSession,
    clearChain,
    clearSession,
    clearAgent,
    clearProject,
    clearAll,
  };
});
