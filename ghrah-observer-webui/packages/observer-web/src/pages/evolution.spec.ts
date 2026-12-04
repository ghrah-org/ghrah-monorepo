// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import Evolution from "./evolution.vue";

const TASK = {
  task_id: "evo-test-1",
  status: "rejected",
  error_code: "no_evolvable_member",
  ability: { full_name: "demo.cutter", version: "0.1.0", digest: "sha256:" + "a".repeat(64) },
  created_at: "2026-11-30T00:00:00Z",
  pool: { count: 2 },
  goal_report: { total: 2, included: 1, excluded: 1, needs_review: 0, excluded_ratio: 0.5 },
  goal_records: [],
  participation: { summary: { participating: 1, evolvable: 0, skipped: 0 }, members: [] },
  subtasks: [],
  artifacts: [{ path: "task.json", size: 10 }],
};

function response(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

describe("Evolution page", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    window.history.replaceState(null, "", "/");
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/v1/evolution/tasks")) return response([TASK]);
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
    expect(wrapper.text()).toContain("task.json");

    await wrapper
      .findAll("button")
      .find((button) => button.text().includes("New task"))!
      .trigger("click");
    await vi.waitFor(() => expect(wrapper.text()).toContain("Demo trajectory"));
    expect(wrapper.text()).toContain("Demo ability");
  });

  it("renders the final task report", async () => {
    const reported = {
      ...TASK,
      status: "done",
      report: {
        status: "done",
        decision: "adopt",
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
      },
    };
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/evolution/tasks")) return response([reported]);
      if (url.includes("/catalog/trajectories")) return response([]);
      if (url.includes("/catalog/abilities")) return response([]);
      if (url.endsWith("/api/v1/evolution/models")) return response([]);
      return response({});
    });

    const wrapper = mount(Evolution);
    await vi.waitFor(() => expect(wrapper.text()).toContain("Task report"));
    expect(wrapper.text()).toContain("缺少参数校验");
    expect(wrapper.text()).toContain("0.1.1");
    expect(wrapper.text()).toContain("Auto-adopted");
  });

  it("uses ?api as the debug HTTP base", async () => {
    window.history.replaceState(null, "", "/?api=http://127.0.0.1:4212/");
    mount(Evolution);
    await vi.waitFor(() => {
      expect(vi.mocked(fetch)).toHaveBeenCalledWith(
        "http://127.0.0.1:4212/api/v1/evolution/tasks",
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
    const paused = { ...TASK, task_id: "evo-paused", status: "created" };
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/evo-paused/start") && init?.method === "POST") {
        return response({ task_id: "evo-paused", job: "queued" });
      }
      if (url.endsWith("/api/v1/evolution/tasks")) return response([paused]);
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
    const failed = { ...TASK, task_id: "evo-failed", status: "failed", error_code: "run_error" };
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/evo-failed/retry") && init?.method === "POST") {
        return response({ task_id: "evo-failed", job: "queued" });
      }
      if (url.endsWith("/api/v1/evolution/tasks")) return response([failed]);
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
        return response({ ...TASK, task_id: "evo-create-start", status: "created" });
      }
      if (url.endsWith("/api/v1/evolution/tasks")) return response([TASK]);
      if (url.endsWith("/evo-create-start/start") && init?.method === "POST") {
        return response({ task_id: "evo-create-start", job: "queued" });
      }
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
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/evolution/tasks")) return response([TASK]);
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

  it("opens artifacts as a read-only preview instead of a download link", async () => {
    const wrapper = mount(Evolution);
    await vi.waitFor(() => expect(wrapper.text()).toContain("evo-test-1"));
    expect(wrapper.find("a.artifact").exists()).toBe(false);

    await wrapper.find("button.artifact-open").trigger("click");
    await vi.waitFor(() => expect(wrapper.text()).toContain("Preview (read-only)"));
    expect(wrapper.find(".artifact-preview").exists()).toBe(true);
    expect(wrapper.text()).toContain("task.json");

    await wrapper.get(".artifact-preview .btn.icon").trigger("click");
    expect(wrapper.find(".artifact-preview").exists()).toBe(false);
  });
});
