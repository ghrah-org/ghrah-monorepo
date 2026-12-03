// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import type { PythonHalfInfo, TaskClaimPayload, TaskInfoPayload } from "@ghrah/protocol";
import { describe, expect, it, vi } from "vitest";
import { MockState } from "./state.js";
import {
  AgentSnapshotSchema,
  CommandType,
  TurnRollbackPreviewViewSchema,
  TurnRollbackViewSchema,
} from "@ghrah/protocol";

describe("stable mock entities", () => {
  it("keeps chain iterations increasing across messages and restarts", () => {
    vi.useFakeTimers();
    const state = new MockState({ simulateChains: true, chainIntervalMs: 100 });
    try {
      const project = state.handleCommand(CommandType.PROJECT_CREATE, { name: "iterations" })
        .data as { project: { project_id: string } };
      const snapshot = AgentSnapshotSchema.parse(
        state.handleCommand(CommandType.AGENT_ENTITY_CREATE, {
          project_id: project.project.project_id,
          name: "worker",
          template_id: "mock.agent",
          revision: 1,
          start: true,
        }).data,
      );
      const iterations: number[] = [];
      state.emit = (type, payload) => {
        if (type === "action_chain_updated")
          iterations.push((payload.node as { iteration: number }).iteration);
      };
      vi.advanceTimersByTime(100);
      expect(
        state.handleCommand(CommandType.SEND_MESSAGE, {
          ...snapshot.identity,
          target: "worker",
          content: "hello",
        }).success,
      ).toBe(true);
      const operation = (type: string) =>
        state.handleCommand(CommandType.AGENT_ENTITY, {
          ...snapshot.identity,
          operation: { type },
        });
      operation("stop");
      operation("start");
      vi.advanceTimersByTime(100);
      expect(iterations).toEqual([1, 2, 3]);
    } finally {
      state.dispose();
      vi.useRealTimers();
    }
  });
  it("rejects malformed and cross-project messages without committing a turn", () => {
    const state = new MockState();
    const first = state.handleCommand(CommandType.PROJECT_CREATE, { name: "first" }).data as {
      project: { project_id: string };
    };
    const second = state.handleCommand(CommandType.PROJECT_CREATE, { name: "second" }).data as {
      project: { project_id: string };
    };
    const create = (projectId: string, name: string) =>
      AgentSnapshotSchema.parse(
        state.handleCommand(CommandType.AGENT_ENTITY_CREATE, {
          project_id: projectId,
          name,
          template_id: "mock.agent",
          revision: 1,
          start: true,
        }).data,
      );
    const source = create(first.project.project_id, "worker");
    const foreign = create(second.project.project_id, "peer");
    const payload = { ...source.identity, target: "worker", content: "hello" };
    const before = state.handleCommand(CommandType.AGENT_ENTITY, {
      ...source.identity,
      operation: { type: "snapshot" },
    });
    for (const execute of [
      null,
      "bad",
      { name: "send_message", args: { target: foreign.identity.agent_id, content: "hello" } },
    ]) {
      expect(
        state.handleCommand(CommandType.SEND_MESSAGE, {
          ...payload,
          metadata: { execute_ability: execute },
        }).success,
      ).toBe(false);
    }
    const after = AgentSnapshotSchema.parse(
      state.handleCommand(CommandType.AGENT_ENTITY, {
        ...source.identity,
        operation: { type: "snapshot" },
      }).data,
    );
    expect(after.context).toEqual(AgentSnapshotSchema.parse(before.data).context);
    const inbox = state.handleCommand(CommandType.AGENT_ENTITY, {
      ...source.identity,
      operation: { type: "mailbox.list_inbox" },
    });
    expect(inbox.data).toEqual({ items: [], next_before_seq: null });
    const session = state.handleCommand(CommandType.AGENT_ENTITY, {
      ...source.identity,
      operation: { type: "context.create_session" },
    }).data as { session: { system_prompt: string } };
    // 提示词来自模板填充（不再由创建请求传入），Session 继承的是模板内容。
    expect(session.session.system_prompt).toContain("mock Agent");
    state.dispose();
  });
  it("preserves identity and history across stop/start, checks revisions and incarnations", () => {
    const state = new MockState();
    const created = state.handleCommand(CommandType.PROJECT_CREATE, { name: "entities" });
    const projectId = (created.data as { project: { project_id: string } }).project.project_id;
    const entity = (agentId: string, operation: Record<string, unknown>) =>
      state.handleCommand(CommandType.AGENT_ENTITY, {
        project_id: projectId,
        agent_id: agentId,
        operation,
      });
    const result = state.handleCommand(CommandType.AGENT_ENTITY_CREATE, {
      project_id: projectId,
      name: "worker",
      template_id: "mock.agent",
      revision: 1,
      start: false,
    });
    expect(result.success).toBe(true);
    const stopped = AgentSnapshotSchema.parse(result.data);
    expect(stopped.runtime.availability).toBe("offline");
    expect(stopped.context.session_count).toBe(0);
    const agentId = stopped.identity.agent_id;
    const running = AgentSnapshotSchema.parse(
      entity(agentId, {
        type: "start",
        expected_revision: stopped.specification_revision,
      }).data,
    );
    expect(running.runtime.availability).toBe("online");
    expect(
      entity(agentId, { type: "stop", expected_revision: stopped.specification_revision }).error,
    ).toBe("agent_specification_conflict");
    expect(entity(agentId, { type: "stop", expected_incarnation_id: "obsolete" }).error).toBe(
      "agent_incarnation_conflict",
    );
    const stoppedAgain = AgentSnapshotSchema.parse(entity(agentId, { type: "stop" }).data);
    expect(stoppedAgain.specification.desired_state).toBe("stopped");
    expect(stoppedAgain.runtime.incarnation_id).toBeNull();
    expect(stoppedAgain.context.active_session_id).toBe(running.context.active_session_id);
    expect(entity(agentId, { type: "context.list_sessions" }).success).toBe(true);
    expect(entity(agentId, { type: "context.create_session" }).error).toBe("agent_not_running");
    const restarted = AgentSnapshotSchema.parse(entity(agentId, { type: "start" }).data);
    expect(restarted.identity).toEqual(running.identity);
    expect(restarted.runtime.incarnation_id).not.toBe(running.runtime.incarnation_id);
    expect(restarted.context.active_session_id).toBe(running.context.active_session_id);
    expect(
      state.handleCommand(CommandType.AGENT_ENTITY, {
        project_id: "other-project",
        agent_id: agentId,
        operation: { type: "snapshot" },
      }).success,
    ).toBe(false);
    state.dispose();
  });
});

function pyHalf(overrides: Partial<PythonHalfInfo> = {}): PythonHalfInfo {
  return {
    plugin_id: "task-commit-attribution",
    version: "0.1.0",
    provides: ["checker/commit-exists", "evidence-kind/git_commit"],
    requires_capabilities: [],
    instances: [],
    ...overrides,
  };
}

function seedTask(): TaskInfoPayload {
  return {
    task_id: "t1",
    project_id: "p1",
    title: "x",
    description: "",
    agent_id: null,
    agent_name: null,
    status: "delivered",
    priority: "normal",
    parent_id: null,
    dependencies: [],
    result: null,
    error: null,
    created_at: "",
    updated_at: "",
    started_at: null,
    completed_at: null,
    metadata: {},
    verification: null,
  };
}

function seedClaim(): TaskClaimPayload {
  return {
    claim_id: "c1",
    task_id: "t1",
    claimant_type: "agent",
    claimant_id: "a1",
    claimant_name: null,
    note: null,
    evidence: [
      {
        evidence_id: "e1",
        kind: "git_commit",
        ref: "repo@abc",
        digest: null,
        payload: {},
        created_by: "a1",
        created_at: "",
      },
    ],
    state: "submitted",
    checks: [],
    verdict_by: null,
    verdict_at: null,
    verdict_reason: null,
    provenance: null,
    created_at: "",
  };
}

function seededState(): MockState {
  const state = new MockState();
  state.pythonHalves = [
    pyHalf(),
    pyHalf({ plugin_id: "stale-plugin", version: "0.2.0" }),
    pyHalf({
      plugin_id: "py-only",
      version: "1.0.0",
      provides: ["capability:x"],
      requires_capabilities: ["webview-sandbox"],
    }),
  ];
  state.tasks.set("t1", seedTask());
  state.tasks.set("t2", { ...seedTask(), task_id: "t2", project_id: "p2" });
  const claim = seedClaim();
  state.claims.set(claim.claim_id, claim);
  for (const item of claim.evidence) state.evidence.set(item.evidence_id, item);
  return state;
}

describe("MockState plugin negotiation", () => {
  it("matched for same-version halves with merged provides", () => {
    const state = seededState();
    const outcome = state.handleCommand("plugin_negotiate", {
      enabled_ts: [
        {
          plugin_id: "task-commit-attribution",
          version: "0.1.0",
          provides: ["badge-renderer/git_commit"],
        },
      ],
    });
    expect(outcome.success).toBe(true);
    const data = outcome.data as Record<string, unknown>;
    expect(data.matched).toEqual([
      {
        plugin_id: "task-commit-attribution",
        version: "0.1.0",
        provides: [
          "checker/commit-exists",
          "evidence-kind/git_commit",
          "badge-renderer/git_commit",
        ],
        instances: [],
      },
    ]);
    expect(data.version_conflicts).toEqual([]);
    expect(data.missing_capabilities).toEqual(["webview-sandbox"]);
    expect((data.python_only as Array<{ plugin_id: string }>).map((x) => x.plugin_id)).toEqual([
      "stale-plugin",
      "py-only",
    ]);
    expect(data.ts_only as unknown[]).toEqual([]);
  });

  it("version conflict when halves differ", () => {
    const state = seededState();
    const outcome = state.handleCommand("plugin_negotiate", {
      enabled_ts: [
        { plugin_id: "stale-plugin", version: "9.9.9", provides: [] },
        { plugin_id: "unknown-ts-plugin", version: "0.0.1", provides: [] },
      ],
    });
    const data = outcome.data as Record<string, unknown>;
    expect(data.version_conflicts).toEqual([
      { plugin_id: "stale-plugin", python_version: "0.2.0", ts_version: "9.9.9" },
    ]);
    expect((data.ts_only as Array<{ plugin_id: string }>).map((x) => x.plugin_id)).toEqual([
      "unknown-ts-plugin",
    ]);
  });

  it("empty enabled_ts yields python_only for all declared halves", () => {
    const state = seededState();
    const outcome = state.handleCommand("plugin_negotiate", { enabled_ts: [] });
    const data = outcome.data as Record<string, unknown>;
    expect(data.matched).toEqual([]);
    expect((data.python_only as unknown[]).length).toBe(3);
  });

  it("rejects invalid payload", () => {
    const state = new MockState();
    const outcome = state.handleCommand("plugin_negotiate", { enabled_ts: "nope" });
    expect(outcome.success).toBe(false);
  });
});

describe("MockState task attribution commands", () => {
  it("task_dump returns seeded tasks/claims/evidence with claim-embedded evidence", () => {
    const state = seededState();
    const outcome = state.handleCommand("task_dump", {});
    expect(outcome.success).toBe(true);
    const data = outcome.data as Record<string, unknown>;
    expect((data.tasks as Array<{ task_id: string }>).map((t) => t.task_id).sort()).toEqual([
      "t1",
      "t2",
    ]);
    expect((data.claims as Array<{ claim_id: string }>).map((c) => c.claim_id)).toEqual(["c1"]);
    expect((data.evidence as Array<{ evidence_id: string }>).map((e) => e.evidence_id)).toEqual([
      "e1",
    ]);
  });

  it("task_dump filters by project and applies limit to tasks", () => {
    const state = seededState();
    const byProject = state.handleCommand("task_dump", { project_id: "p2" });
    const data = byProject.data as Record<string, unknown>;
    expect((data.tasks as unknown[]).length).toBe(1);
    expect(data.claims).toEqual([]);

    const limited = state.handleCommand("task_dump", { limit: 1 });
    expect(((limited.data as Record<string, unknown>).tasks as unknown[]).length).toBe(1);
  });

  it("task_list_claims filters by task and state", () => {
    const state = seededState();
    const byTask = state.handleCommand("task_list_claims", { task_id: "t1" });
    const data = byTask.data as Record<string, unknown>;
    expect((data.claims as unknown[]).length).toBe(1);
    expect(data.count).toBe(1);

    const none = state.handleCommand("task_list_claims", { state: "verified" });
    expect((none.data as Record<string, unknown>).claims).toEqual([]);
  });
});

describe("injection acceptance and queued cancellation", () => {
  it("returns a queued acceptance and permits explicit cancel and retry", () => {
    const state = new MockState();
    try {
      const created = state.handleCommand(CommandType.PROJECT_CREATE, { name: "queue" }).data as {
        project: { project_id: string };
      };
      const agent = AgentSnapshotSchema.parse(
        state.handleCommand(CommandType.AGENT_ENTITY_CREATE, {
          project_id: created.project.project_id,
          name: "worker",
          template_id: "mock.agent",
          revision: 1,
          start: true,
        }).data,
      );
      const payload = {
        ...agent.identity,
        target: "worker",
        content: "correct this",
        delivery_policy: "inject",
        metadata: { request_id: "retry-key" },
      };
      const accepted = state.handleCommand(CommandType.SEND_MESSAGE, payload);
      const receipt = accepted.data as {
        message_id: string;
        accepted_at: number;
        deliveries: { delivery_id: string; policy_applied: boolean; display_state: string }[];
      };
      expect(accepted.success).toBe(true);
      expect(receipt.deliveries[0].policy_applied).toBe(false);
      expect(receipt.deliveries[0].display_state).toBe("queued");
      expect(state.handleCommand(CommandType.SEND_MESSAGE, payload).data).toEqual(receipt);
      const operation = (type: string) =>
        state.handleCommand(CommandType.AGENT_ENTITY, {
          ...agent.identity,
          operation: { type, delivery_id: receipt.deliveries[0].delivery_id },
        });
      const cancelled = operation("mailbox.cancel").data as { delivery: { display_state: string } };
      expect(cancelled.delivery.display_state).toBe("cancelled");
      expect(operation("mailbox.cancel").error).toBe("delivery_not_cancelable");
      expect(operation("mailbox.retry").success).toBe(true);
    } finally {
      state.dispose();
    }
  });

  it("binds mock HITL inputs and rejects cancelling a bound delivery", () => {
    const state = new MockState();
    try {
      const created = state.handleCommand(CommandType.PROJECT_CREATE, { name: "hitl" }).data as {
        project: { project_id: string };
      };
      const agent = AgentSnapshotSchema.parse(
        state.handleCommand(CommandType.AGENT_ENTITY_CREATE, {
          project_id: created.project.project_id,
          name: "worker",
          template_id: "mock.agent",
          revision: 1,
          start: true,
        }).data,
      );
      const hitl = state.triggerHitl("worker", "tool", {}, {}, agent.identity.project_id);
      const receipt = state.handleCommand(CommandType.SEND_MESSAGE, {
        ...agent.identity,
        target: "worker",
        content: "additional",
        delivery_policy: "inject",
      }).data as {
        deliveries: { delivery_id: string; turn_id: string; policy_applied: boolean }[];
      };
      expect(receipt.deliveries[0].turn_id).toBe(hitl.turn_id);
      expect(receipt.deliveries[0].policy_applied).toBe(true);
      const cancelled = state.handleCommand(CommandType.AGENT_ENTITY, {
        ...agent.identity,
        operation: { type: "mailbox.cancel", delivery_id: receipt.deliveries[0].delivery_id },
      });
      expect(cancelled.error).toBe("delivery_not_cancelable");
    } finally {
      state.dispose();
    }
  });
});

it("serves six Room turn examples and a waiting turn through transcript and detail", () => {
  const state = new MockState();
  const project = state.handleCommand(CommandType.PROJECT_CREATE, { name: "turn examples" })
    .data as {
    project: { project_id: string };
  };
  const projectId = project.project.project_id;
  const agent = AgentSnapshotSchema.parse(
    state.handleCommand(CommandType.AGENT_ENTITY_CREATE, {
      project_id: projectId,
      name: "reviewer",
      template_id: "mock.agent",
      revision: 1,
      start: true,
    }).data,
  );
  state.handleCommand(CommandType.ROOM_CREATE, { project_id: projectId, name: "Review" });
  const room = [...state.rooms.values()][0];
  state.seedRoomTurnExamples(room.room_id, agent.identity.agent_id, "waiting");
  state.seedRoomTurnExamples(room.room_id, agent.identity.agent_id, "waiting");
  const transcript = state.roomTranscript(room, { limit: 50 });
  expect(transcript.entries).toHaveLength(7);
  expect(new Set(transcript.entries.map((entry) => entry.author))).toEqual(
    new Set(["user", "Ada"]),
  );
  expect(transcript.turns.map(({ status }) => status)).toEqual([
    "closed",
    "failed",
    "closed",
    "aborted",
    "interrupted",
    "rolled_back",
    "waiting_hitl",
  ]);
  expect(transcript.turns[5].recovery_branch_id).toBe("example-rollback");
  expect(
    state.turnDetail(projectId, agent.identity.agent_id, transcript.turns[1].turn_id)?.nodes,
  ).toEqual([]);
  const compact = state.turnDetail(projectId, agent.identity.agent_id, transcript.turns[2].turn_id);
  expect(compact?.nodes[0]).toMatchObject({
    is_snapshot: true,
    metadata: { node_kind: "compact" },
  });
  state.dispose();
});

describe("MockState turn control commands", () => {
  function controlFixture() {
    const state = new MockState();
    const projectId = (
      state.handleCommand(CommandType.PROJECT_CREATE, { name: "control" }).data as {
        project: { project_id: string };
      }
    ).project.project_id;
    const agent = AgentSnapshotSchema.parse(
      state.handleCommand(CommandType.AGENT_ENTITY_CREATE, {
        project_id: projectId,
        name: "worker",
        template_id: "mock.agent",
        revision: 1,
        start: true,
      }).data,
    );
    state.handleCommand(CommandType.ROOM_CREATE, { project_id: projectId, name: "Control" });
    const room = [...state.rooms.values()][0];
    const ids = state.seedTurnControlTurns(room.room_id, agent.identity.agent_id);
    if (!ids) throw new Error("failed to seed turn-control turns");
    return { state, projectId, agentId: agent.identity.agent_id, ids };
  }

  it("aborts active turns, reports terminal ones, and rejects offline agents", () => {
    const { state, projectId, agentId, ids } = controlFixture();
    try {
      expect(
        state.handleCommand(CommandType.TURN_ABORT, {
          project_id: projectId,
          agent_id: agentId,
          turn_id: ids.open,
          session_id: "another-session",
        }).error,
      ).toBe("turn_not_found");
      const aborted = state.handleCommand(CommandType.TURN_ABORT, {
        project_id: projectId,
        agent_id: agentId,
        turn_id: ids.open,
        reason: "stop",
      });
      expect(aborted.success).toBe(true);
      expect(aborted.data).toMatchObject({
        turn_id: ids.open,
        status: "aborted",
        closing_kind: "external_abort",
        aborted: true,
        already_terminal: false,
        recovery_branch_id: expect.any(String),
      });
      expect(state.turnDetail(projectId, agentId, ids.open)!.turn).toMatchObject({
        status: "aborted",
        abort_reason: "stop",
      });
      const repeated = state.handleCommand(CommandType.TURN_ABORT, {
        project_id: projectId,
        agent_id: agentId,
        turn_id: ids.open,
      });
      expect(repeated.data).toMatchObject({
        already_terminal: true,
        recovery_branch_id: state.turnDetail(projectId, agentId, ids.open)!.turn.recovery_branch_id,
      });

      const terminal = state.handleCommand(CommandType.TURN_ABORT, {
        project_id: projectId,
        agent_id: agentId,
        turn_id: ids.closed,
      });
      expect(terminal.success).toBe(true);
      expect(terminal.data).toMatchObject({ already_terminal: true, aborted: false });

      // 缺 turn_id 时按 Agent 级寻址取剩余活动轮次（waiting_hitl）。
      const byAgent = state.handleCommand(CommandType.TURN_ABORT, {
        project_id: projectId,
        agent_id: agentId,
      });
      expect(byAgent.data).toMatchObject({ turn_id: ids.waiting, aborted: true });

      expect(
        state.handleCommand(CommandType.TURN_ABORT, {
          project_id: projectId,
          agent_id: agentId,
          turn_id: "missing",
        }).error,
      ).toBe("turn_not_found");

      const offline = AgentSnapshotSchema.parse(
        state.handleCommand(CommandType.AGENT_ENTITY_CREATE, {
          project_id: projectId,
          name: "offline-worker",
          template_id: "mock.agent",
          revision: 1,
          start: false,
        }).data,
      );
      expect(
        state.handleCommand(CommandType.TURN_ABORT, {
          project_id: projectId,
          agent_id: offline.identity.agent_id,
          turn_id: ids.closed,
        }).error,
      ).toBe("agent_offline");
    } finally {
      state.dispose();
    }
  });

  it("rolls back finished turns, rejects active ones, and is idempotent", () => {
    const { state, projectId, agentId, ids } = controlFixture();
    try {
      expect(
        state.handleCommand(CommandType.TURN_ROLLBACK, {
          project_id: projectId,
          agent_id: agentId,
          turn_id: ids.open,
        }).error,
      ).toBe("turn_active");

      const rolledBack = state.handleCommand(CommandType.TURN_ROLLBACK, {
        project_id: projectId,
        agent_id: agentId,
        turn_id: ids.closed,
        target: "base",
      });
      expect(rolledBack.success).toBe(true);
      expect(TurnRollbackViewSchema.parse(rolledBack.data)).toMatchObject({
        turn_id: ids.closed,
        status: "rolled_back",
        closing_kind: "rolled_back",
        target: "base",
        already_applied: false,
      });
      expect(state.turnDetail(projectId, agentId, ids.closed)!.turn.status).toBe("rolled_back");

      const replay = state.handleCommand(CommandType.TURN_ROLLBACK, {
        project_id: projectId,
        agent_id: agentId,
        turn_id: ids.closed,
        target: "base",
      });
      expect(replay.success).toBe(true);
      expect(replay.data).toMatchObject({ already_applied: true });

      // 重放目标不同：换 target 或换节点都算冲突，不是幂等成功。
      expect(
        state.handleCommand(CommandType.TURN_ROLLBACK, {
          project_id: projectId,
          agent_id: agentId,
          turn_id: ids.closed,
          target: "node",
          node_id: "node-x",
        }).error,
      ).toBe("rollback_conflict");

      expect(
        state.handleCommand(CommandType.TURN_ROLLBACK, {
          project_id: projectId,
          agent_id: agentId,
          turn_id: "missing",
        }).error,
      ).toBe("turn_not_found");

      const preview = state.rollbackPreview(projectId, agentId, ids.closed, "node", "node-x");
      expect(TurnRollbackPreviewViewSchema.parse(preview)).toMatchObject({
        turn_id: ids.closed,
        target: "node",
        target_node_id: "node-x",
      });
      expect(state.rollbackPreview(projectId, agentId, "missing", "base", null)).toBeNull();
    } finally {
      state.dispose();
    }
  });

  it("replays identical node rollbacks and rejects a changed target", () => {
    const { state, projectId, agentId, ids } = controlFixture();
    try {
      const first = state.handleCommand(CommandType.TURN_ROLLBACK, {
        project_id: projectId,
        agent_id: agentId,
        turn_id: ids.closed,
        target: "node",
        node_id: "node-a",
      });
      expect(first.success).toBe(true);
      expect(TurnRollbackViewSchema.parse(first.data)).toMatchObject({
        target: "node",
        target_node_id: "node-a",
        already_applied: false,
      });

      const same = state.handleCommand(CommandType.TURN_ROLLBACK, {
        project_id: projectId,
        agent_id: agentId,
        turn_id: ids.closed,
        target: "node",
        node_id: "node-a",
      });
      expect(same.success).toBe(true);
      expect(TurnRollbackViewSchema.parse(same.data)).toMatchObject({
        target: "node",
        target_node_id: "node-a",
        already_applied: true,
      });

      expect(
        state.handleCommand(CommandType.TURN_ROLLBACK, {
          project_id: projectId,
          agent_id: agentId,
          turn_id: ids.closed,
          target: "node",
          node_id: "node-b",
        }).error,
      ).toBe("rollback_conflict");
      expect(
        state.handleCommand(CommandType.TURN_ROLLBACK, {
          project_id: projectId,
          agent_id: agentId,
          turn_id: ids.closed,
          target: "base",
        }).error,
      ).toBe("rollback_conflict");
    } finally {
      state.dispose();
    }
  });
});
