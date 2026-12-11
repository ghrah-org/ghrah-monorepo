// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import Evolution from "./evolution.vue";

const TASK_SUMMARY = {
  task_id: "evo-test-1",
  status: "rejected",
  created_at: "2026-11-30T00:00:00Z",
  started_at: "2026-11-30T00:00:01Z",
  finished_at: "2026-11-30T00:00:02Z",
  duration_ms: 1000,
  result_version: null,
  error_code: "no_evolvable_member",
  ability: { full_name: "demo.cutter", version: "0.1.0" },
  subtask_count: 0,
  stage_count: 5,
  decision: "reject",
  payload_bytes: 1024,
};

const STAGE = {
  status: "done",
  revision: 1,
  schema_version: 2,
  payload_sha256: "sha256:" + "a".repeat(64),
  created_at: "2026-11-30T00:00:01Z",
  updated_at: "2026-11-30T00:00:02Z",
  payload_bytes: 128,
};

const VIEW = {
  schema_version: "evolution.task-view/1",
  task: {
    task_id: "evo-test-1",
    status: "rejected",
    created_at: "2026-11-30T00:00:00Z",
    started_at: "2026-11-30T00:00:01Z",
    finished_at: "2026-11-30T00:00:02Z",
    duration_ms: 1000,
    running_since: null,
    result_version: null,
    error_code: "no_evolvable_member",
    error_detail: null,
    revision: 3,
  },
  context: {
    task_id: "evo-test-1",
    ability: { full_name: "demo.cutter", version: "0.1.0" },
    pool: { count: 2 },
    members: [],
    request: { mode: "full" },
  },
  context_meta: {
    schema_version: 2,
    revision: 1,
    sha256: "sha256:" + "b".repeat(64),
    bytes: 512,
    created_at: "2026-11-30T00:00:00Z",
    updated_at: "2026-11-30T00:00:01Z",
  },
  members: [],
  subtasks: [],
  stages: {
    ingest: {
      ...STAGE,
      stage: "ingest",
      payload: {
        summary: {
          trajectories: 2,
          included: 1,
          excluded: 1,
          needs_review: 0,
          participating: 1,
          evolvable: 0,
        },
        goal_report: { records: [] },
        labels: {},
        label_records: [],
        participation: { summary: {}, members: [] },
        eval_split: {},
      },
    },
    analysis: {
      ...STAGE,
      stage: "analysis",
      payload: { summary: { records: 0, rejected: 0 }, members: [] },
    },
    synthesis: {
      ...STAGE,
      stage: "synthesis",
      payload: { summary: { members: 0, clusters: 0, patches: 0 }, members: [] },
    },
    aggregate: {
      ...STAGE,
      stage: "aggregate",
      payload: {
        status: "no_patch",
        ability: {
          full_name: "demo.cutter",
          base_version: "0.1.0",
          new_version: "0.1.1",
          package_digest: "sha256:" + "c".repeat(64),
        },
        members: [],
        warnings: [],
      },
    },
    evaluation: {
      ...STAGE,
      stage: "evaluation",
      payload: {
        decision: "reject",
        verification: { ok: false, checks: [] },
        eval_set: {},
        model_alignment: {},
        summary: {},
        cases: [],
        ablation: {},
      },
    },
  },
  stage_order: ["ingest", "analysis", "synthesis", "aggregate", "evaluation"],
  report: null,
  storage: {
    measure: "utf8-bytes",
    rows: { tasks: 1, task_context: 1, subtasks: 0, task_state: 5 },
    bytes: {
      context: 512,
      stages: { ingest: 128, analysis: 128, synthesis: 128, aggregate: 128, evaluation: 128 },
      stage_total: 640,
      context_plus_stages: 1152,
    },
  },
  capabilities: {
    start: false,
    retry: false,
    cancel: false,
    adopt: false,
    rollback: false,
    refresh: true,
    download_artifacts: false,
  },
  etag: '"sha256:demo"',
};

function response(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

function viewFor(taskId: string, status = "rejected", overrides: Record<string, unknown> = {}) {
  const decision = status === "done" ? "adopt" : status === "rejected" ? "reject" : null;
  const taskOverride = overrides.task as Record<string, unknown> | undefined;
  const capabilityOverride = overrides.capabilities as Record<string, boolean> | undefined;
  return {
    ...VIEW,
    ...overrides,
    task: {
      ...VIEW.task,
      task_id: taskId,
      status,
      ...taskOverride,
    },
    stages: {
      ...VIEW.stages,
      evaluation: {
        ...VIEW.stages.evaluation,
        payload: {
          ...VIEW.stages.evaluation.payload,
          decision,
        },
      },
    },
    capabilities: {
      ...VIEW.capabilities,
      start: status === "created",
      retry: status === "failed",
      cancel: false,
      ...capabilityOverride,
    },
  };
}

function summaryFor(taskId: string, status = "rejected") {
  return { ...TASK_SUMMARY, task_id: taskId, status };
}

function taskList(items: unknown[] = [TASK_SUMMARY]) {
  return response({ items, next_cursor: null });
}

function viewResponse(input: RequestInfo | URL) {
  const match = String(input).match(/\/tasks\/([^/]+)\/view$/);
  return response(viewFor(match ? decodeURIComponent(match[1]) : "evo-test-1"));
}

describe("Evolution page", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    window.history.replaceState(null, "", "/");
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/api/v1/evolution/tasks?limit=100")) return taskList();
        if (/\/tasks\/[^/]+\/view$/.test(url)) return viewResponse(input);
        if (url.includes("/catalog/trajectories")) {
          return response([
            {
              session_id: "s1",
              project_id: "p1",
              project_name: "Project One",
              branch_id: "b1",
              title: "Demo trajectory",
              node_count: 2,
              updated_at: "2026-11-30T00:00:00Z",
              ability_names: ["tool-a"],
            },
          ]);
        }
        if (url.includes("/catalog/abilities")) {
          return response([
            {
              full_name: "demo.cutter",
              version: "0.1.0",
              title: "Demo ability",
              member_count: 1,
              skill_count: 1,
            },
          ]);
        }
        if (url.endsWith("/api/v1/evolution/models")) {
          return response([{ name: "demo-model", model_name: "demo-model" }]);
        }
        return response({});
      }),
    );
  });

  it("loads live tasks and opens the task catalog", async () => {
    const wrapper = mount(Evolution);
    await vi.waitFor(() => expect(wrapper.text()).toContain("evo-test-1"));
    expect(wrapper.text()).toContain("no_evolvable_member");
    expect(wrapper.text()).not.toContain("task.json");

    await wrapper
      .findAll("button")
      .find((button) => button.text().includes("New task"))!
      .trigger("click");
    await vi.waitFor(() => expect(wrapper.text()).toContain("Demo trajectory"));
    expect(wrapper.text()).toContain("Demo ability");
  });

  it("renders the final task report", async () => {
    const report = {
      status: "done",
      decision: "adopt",
      summary: { trajectories: 2, records: 1, changes: 1, verification_ok: true },
      problems: [{ member_key: "demo-skill", kind: "failure_causes", title: "缺少参数校验" }],
      changes: [{ member_key: "demo-skill", files: 2, applied: 1 }],
      verification: { ok: true, checks: [{ id: "manifest", ok: true, detail: "ok" }] },
      version: {
        base_version: "0.1.0",
        candidate_version: "0.1.1",
        adopted: true,
        installed_version: "0.1.1",
      },
      notices: [],
    };
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/evolution/tasks?limit=100")) {
        return taskList([summaryFor("evo-test-1", "done")]);
      }
      if (/\/tasks\/[^/]+\/view$/.test(url)) {
        return response(viewFor("evo-test-1", "done", { report }));
      }
      if (url.includes("/catalog/trajectories")) return response([]);
      if (url.includes("/catalog/abilities")) return response([]);
      if (url.endsWith("/api/v1/evolution/models")) return response([]);
      return response({});
    });

    const wrapper = mount(Evolution);
    await vi.waitFor(() => expect(wrapper.text()).toContain("evo-test-1"));
    const reportTab = wrapper
      .findAll(".evo-tabs button")
      .find((button) => button.text().includes("Report"));
    expect(reportTab).toBeTruthy();
    await reportTab!.trigger("click");
    await vi.waitFor(() => expect(wrapper.text()).toContain("缺少参数校验"));
    expect(wrapper.text()).toContain("0.1.1");
    expect(wrapper.text()).toContain("ok");
    expect(wrapper.text()).not.toContain("Auto-adopted");
  });

  it("uses ?api as the debug HTTP base", async () => {
    window.history.replaceState(null, "", "/?api=http://127.0.0.1:4212/");
    mount(Evolution);
    await vi.waitFor(() => {
      expect(vi.mocked(fetch)).toHaveBeenCalledWith(
        "http://127.0.0.1:4212/api/v1/evolution/tasks?limit=100",
        expect.anything(),
      );
    });
  });

  it("creates a task from selected trajectory and ability", async () => {
    const wrapper = mount(Evolution);
    await vi.waitFor(() => expect(wrapper.text()).toContain("evo-test-1"));
    await wrapper
      .findAll("button")
      .find((button) => button.text().includes("New task"))!
      .trigger("click");
    await vi.waitFor(() => expect(wrapper.text()).toContain("Demo trajectory"));

    await wrapper.find('input[type="checkbox"]').setValue(true);
    await wrapper.find('input[type="radio"]').setValue(true);
    const create = wrapper
      .findAll("button")
      .find((button) => button.text().includes("Create task"))!;
    await vi.waitFor(() => expect(create.attributes("disabled")).toBeUndefined());
    await create.trigger("click");

    await vi.waitFor(() => {
      const call = vi
        .mocked(fetch)
        .mock.calls.find(
          ([url, init]) =>
            String(url).endsWith("/api/v1/evolution/tasks") && init?.method === "POST",
        );
      expect(call).toBeTruthy();
      expect(JSON.parse(String(call?.[1]?.body))).toMatchObject({
        selections: [{ project_id: "p1", session_id: "s1" }],
        ability_full_name: "demo.cutter",
        mode: "full",
      });
    });
  });

  it("starts a paused task from the inspector", async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/evo-paused/start") && init?.method === "POST") {
        return response({ task_id: "evo-paused", job: "queued" });
      }
      if (url.includes("/api/v1/evolution/tasks?limit=100")) {
        return taskList([summaryFor("evo-paused", "created")]);
      }
      if (/\/tasks\/[^/]+\/view$/.test(url)) return response(viewFor("evo-paused", "created"));
      if (url.includes("/catalog/trajectories")) return response([]);
      if (url.includes("/catalog/abilities")) return response([]);
      if (url.endsWith("/api/v1/evolution/models")) return response([]);
      return response({});
    });

    const wrapper = mount(Evolution);
    await vi.waitFor(() => expect(wrapper.text()).toContain("evo-paused"));
    const start = wrapper.findAll("button").find((button) => button.text().trim() === "Start")!;
    expect(start.attributes("disabled")).toBeUndefined();
    await start.trigger("click");

    await vi.waitFor(() => {
      const call = vi
        .mocked(fetch)
        .mock.calls.find(
          ([url, init]) =>
            String(url).endsWith("/api/v1/evolution/tasks/evo-paused/start") &&
            init?.method === "POST",
        );
      expect(call).toBeTruthy();
    });
  });

  it("retries a failed task from the inspector", async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/evo-failed/retry") && init?.method === "POST") {
        return response({ task_id: "evo-failed", job: "queued" });
      }
      if (url.includes("/api/v1/evolution/tasks?limit=100")) {
        return taskList([summaryFor("evo-failed", "failed")]);
      }
      if (/\/tasks\/[^/]+\/view$/.test(url)) return response(viewFor("evo-failed", "failed"));
      if (url.includes("/catalog/trajectories")) return response([]);
      if (url.includes("/catalog/abilities")) return response([]);
      if (url.endsWith("/api/v1/evolution/models")) return response([]);
      return response({});
    });

    const wrapper = mount(Evolution);
    await vi.waitFor(() => expect(wrapper.text()).toContain("evo-failed"));
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const retry = wrapper.findAll("button").find((button) => button.text().trim() === "Retry")!;
    expect(retry.attributes("disabled")).toBeUndefined();
    await retry.trigger("click");

    await vi.waitFor(() => {
      const call = vi
        .mocked(fetch)
        .mock.calls.find(
          ([url, init]) =>
            String(url).endsWith("/api/v1/evolution/tasks/evo-failed/retry") &&
            init?.method === "POST",
        );
      expect(call).toBeTruthy();
    });
  });

  it("creates a task and starts it explicitly", async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/evolution/tasks") && init?.method === "POST") {
        return response(summaryFor("evo-create-start", "created"));
      }
      if (url.endsWith("/evo-create-start/start") && init?.method === "POST") {
        return response({ task_id: "evo-create-start", job: "queued" });
      }
      if (url.includes("/api/v1/evolution/tasks?limit=100")) return taskList();
      if (/\/tasks\/[^/]+\/view$/.test(url)) return viewResponse(input);
      if (url.includes("/catalog/trajectories")) {
        return response([
          {
            session_id: "s1",
            project_id: "p1",
            project_name: "Project One",
            branch_id: "b1",
            title: "Demo trajectory",
            node_count: 2,
            updated_at: "2026-11-30T00:00:00Z",
            ability_names: ["tool-a"],
          },
        ]);
      }
      if (url.includes("/catalog/abilities")) {
        return response([
          {
            full_name: "demo.cutter",
            version: "0.1.0",
            title: "Demo ability",
            member_count: 1,
            skill_count: 1,
          },
        ]);
      }
      if (url.endsWith("/api/v1/evolution/models")) {
        return response([{ name: "demo-model", model_name: "demo-model" }]);
      }
      return response({});
    });

    const wrapper = mount(Evolution);
    await vi.waitFor(() => expect(wrapper.text()).toContain("evo-test-1"));
    await wrapper
      .findAll("button")
      .find((button) => button.text().includes("New task"))!
      .trigger("click");
    await vi.waitFor(() => expect(wrapper.text()).toContain("Demo trajectory"));
    await wrapper.find('input[type="checkbox"]').setValue(true);
    await wrapper.find('input[type="radio"]').setValue(true);
    const createAndStart = wrapper
      .findAll("button")
      .find((button) => button.text().includes("Create & start"))!;
    await vi.waitFor(() => expect(createAndStart.attributes("disabled")).toBeUndefined());
    await createAndStart.trigger("click");

    await vi.waitFor(() => {
      const call = vi
        .mocked(fetch)
        .mock.calls.find(
          ([url, init]) =>
            String(url).endsWith("/api/v1/evolution/tasks/evo-create-start/start") &&
            init?.method === "POST",
        );
      expect(call).toBeTruthy();
    });
  });

  it("allows selecting trajectories across projects with the same name", async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/evolution/tasks") && init?.method === "POST") {
        return response(summaryFor("evo-multi", "created"));
      }
      if (url.includes("/api/v1/evolution/tasks?limit=100")) return taskList();
      if (/\/tasks\/[^/]+\/view$/.test(url)) return viewResponse(input);
      if (url.includes("/catalog/trajectories")) {
        return response([
          {
            session_id: "s1",
            project_id: "p1",
            project_name: "Customer",
            branch_id: "b1",
            title: "First project",
            node_count: 2,
            updated_at: "2026-11-30T00:00:00Z",
            ability_names: ["tool-a"],
          },
          {
            session_id: "s2",
            project_id: "p1",
            project_name: "Customer",
            branch_id: "b2",
            title: "First project 2",
            node_count: 2,
            updated_at: "2026-11-30T00:00:00Z",
            ability_names: ["tool-a"],
          },
          {
            session_id: "s3",
            project_id: "p2",
            project_name: "Customer",
            branch_id: "b3",
            title: "Second project",
            node_count: 2,
            updated_at: "2026-11-30T00:00:00Z",
            ability_names: ["tool-a"],
          },
        ]);
      }
      if (url.includes("/catalog/abilities")) {
        return response([
          {
            full_name: "demo.cutter",
            version: "0.1.0",
            title: "Demo ability",
            member_count: 1,
            skill_count: 1,
          },
        ]);
      }
      if (url.endsWith("/api/v1/evolution/models")) {
        return response([{ name: "demo-model", model_name: "demo-model" }]);
      }
      return response({});
    });

    const wrapper = mount(Evolution);
    await vi.waitFor(() => expect(wrapper.text()).toContain("evo-test-1"));
    await wrapper
      .findAll("button")
      .find((button) => button.text().includes("New task"))!
      .trigger("click");
    await vi.waitFor(() => expect(wrapper.text()).toContain("First project"));

    await wrapper
      .findAll("button")
      .find((button) => button.text().includes("Select visible"))!
      .trigger("click");
    expect(wrapper.text()).toContain("3 selected");
    const checkboxes = wrapper.findAll('input[type="checkbox"]');
    expect(checkboxes).toHaveLength(3);
    expect(checkboxes.map((item) => (item.element as HTMLInputElement).checked)).toEqual([
      true,
      true,
      true,
    ]);

    await wrapper.find('input[type="radio"]').setValue(true);
    const create = wrapper
      .findAll("button")
      .find((button) => button.text().includes("Create task"))!;
    await vi.waitFor(() => expect(create.attributes("disabled")).toBeUndefined());
    await create.trigger("click");
    await vi.waitFor(() => {
      const call = vi
        .mocked(fetch)
        .mock.calls.find(
          ([url, init]) =>
            String(url).endsWith("/api/v1/evolution/tasks") && init?.method === "POST",
        );
      expect(JSON.parse(String(call?.[1]?.body))).toMatchObject({
        selections: [
          { project_id: "p1", session_id: "s1" },
          { project_id: "p1", session_id: "s2" },
          { project_id: "p2", session_id: "s3" },
        ],
      });
    });
  });

  it("shows raw stage data instead of artifact previews", async () => {
    const wrapper = mount(Evolution);
    await vi.waitFor(() => expect(wrapper.text()).toContain("evo-test-1"));
    expect(wrapper.find("a.artifact").exists()).toBe(false);
    expect(wrapper.find(".artifact-preview").exists()).toBe(false);

    const raw = wrapper.findAll("button").find((button) => button.text().trim() === "Raw data");
    expect(raw).toBeTruthy();
    await raw!.trigger("click");
    await vi.waitFor(() => expect(wrapper.find(".evo-raw-panel").exists()).toBe(true));
    expect(wrapper.find(".evo-raw-code").text()).toContain('"schema_version"');
  });
});
