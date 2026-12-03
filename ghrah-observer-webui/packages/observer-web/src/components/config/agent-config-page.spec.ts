// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import type { AgentTemplateDetailView, AgentTemplateSummaryView } from "@ghrah/protocol";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = {
  list: vi.fn(),
  get: vi.fn(),
  create: vi.fn(),
  update: vi.fn(),
  versions: vi.fn(),
  references: vi.fn(),
  archive: vi.fn(),
  unarchive: vi.fn(),
};

const hoisted = vi.hoisted(() => {
  const calls: { method: string; path: string; body?: unknown }[] = [];

  class FakeHttpClient {
    constructor(_options: unknown) {}

    async get(path: string): Promise<unknown> {
      calls.push({ method: "GET", path });
      if (path === "/api/v1/projects") {
        return {
          projects: [{ project_id: "p1", name: "default", version: 7, archived_at: null }],
        };
      }
      if (path === "/api/v1/ability-package-groups") {
        return {
          scope: "distribution",
          groups: [
            {
              full_name: "acme.workbench",
              ability_type: "external",
              latest_version: "0.3.0",
              versions: [
                { version: "0.2.0", operations: ["legacy"] },
                { version: "0.3.0", operations: ["presentation"] },
              ],
            },
          ],
        };
      }
      throw new Error(`unexpected GET ${path}`);
    }

    async post(path: string, body: unknown): Promise<unknown> {
      calls.push({ method: "POST", path, body });
      return {};
    }
  }

  return { calls, FakeHttpClient };
});

const httpCalls = hoisted.calls;

vi.mock("@ghrah/observer-core", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@ghrah/observer-core")>();
  return {
    ...actual,
    HttpClient: hoisted.FakeHttpClient,
    useConnectionStore: () => ({ httpBaseUrl: "http://127.0.0.1:4112", apiToken: undefined }),
    createAgentTemplatesApi: () => api,
  };
});

import AgentConfigPage from "./agent-config-page.vue";

const SUMMARY: AgentTemplateSummaryView = {
  format: "ghrah.agent-templates.summary.v1",
  template_id: "t1",
  revision: 2,
  is_latest: true,
  metadata: {
    namespace: "writing",
    name: "weekly",
    title: "周报助手",
    description: "",
    tags: ["demo"],
    icon: "",
    deprecated: false,
  },
  created_at: "2026-11-18T00:00:00Z",
  updated_at: "2026-11-18T00:00:00Z",
  archived_at: null,
  reference_count: 3,
};

const DETAIL: AgentTemplateDetailView = {
  format: "ghrah.agent-templates.v1",
  template_id: "t1",
  revision: 2,
  is_latest: true,
  metadata: SUMMARY.metadata,
  model: { endpoint_name: "glm-5.3", model_overrides: null },
  prompt: { system_prompt: "先列事实，再给结论。" },
  context_policy: {
    max_iterations: 6,
    communication_timeout: 300,
    window: null,
    overrides: null,
  },
  available_members: [],
  permission_request: {
    auto_approve: [],
    require_approval_by_default: true,
    safe_extra_commands: [],
    safe_extra_sub_commands: null,
  },
  path_request: [],
  created_at: SUMMARY.created_at,
  updated_at: SUMMARY.updated_at,
  archived_at: null,
  reference_count: 3,
};

function workbenchMember(
  key: string,
  version: string,
): AgentTemplateDetailView["available_members"][number] {
  return {
    namespace: "acme",
    name: "workbench",
    member: `acme.workbench.${key}`,
    type: "operation",
    version,
    ability_type: "external",
  };
}

function mountPage() {
  const pinia = createPinia();
  setActivePinia(pinia);
  return mount(AgentConfigPage, { global: { plugins: [pinia] } });
}

function buttonByText(
  wrapper: ReturnType<typeof mountPage>,
  text: string,
): ReturnType<typeof wrapper.findAll>[number] | undefined {
  return wrapper.findAll("button").find((button) => button.text().includes(text));
}

describe("AgentConfigPage (templates)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    httpCalls.length = 0;
    api.list.mockResolvedValue({ templates: [] });
    api.get.mockResolvedValue(DETAIL);
    api.versions.mockResolvedValue({ template_id: "t1", revisions: [] });
  });

  it("shows the empty state when the library has no templates", async () => {
    const wrapper = mountPage();
    await flushPromises();
    expect(api.list).toHaveBeenCalled();
    expect(wrapper.text()).toContain("No templates yet");
  });

  it("renders a card per template with identity, version and references", async () => {
    api.list.mockResolvedValue({ templates: [SUMMARY] });
    const wrapper = mountPage();
    await flushPromises();

    expect(wrapper.text()).toContain("周报助手");
    expect(wrapper.text()).toContain("writing.weekly");
    expect(wrapper.text()).toContain("v2");
    expect(wrapper.text()).toContain("latest");
    expect(wrapper.text()).toContain("Agents: 3");
  });

  it("filters cards by the search box", async () => {
    api.list.mockResolvedValue({ templates: [SUMMARY] });
    const wrapper = mountPage();
    await flushPromises();

    await wrapper.find("input[type=search]").setValue("nothing");
    expect(wrapper.text()).toContain("No template matches this search.");
  });

  it("asks the server for history when the toggle is switched on", async () => {
    api.list.mockResolvedValueOnce({ templates: [SUMMARY] }).mockResolvedValueOnce({
      templates: [{ ...SUMMARY, revision: 1, is_latest: false }, SUMMARY],
    });
    const wrapper = mountPage();
    await flushPromises();

    const history = wrapper.findAll("input[type=checkbox]")[1];
    await history!.setValue(true);
    await flushPromises();

    expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ includeHistory: true }));
    const archiveButtons = wrapper.findAll<HTMLButtonElement>(".template-card-actions .btn-ghost");
    expect(archiveButtons.map((button) => button.element.disabled)).toEqual([true, false]);
  });

  it("enables an archived template and refreshes its card and open details", async () => {
    const archivedAt = "2026-11-19T00:00:00Z";
    api.list
      .mockResolvedValueOnce({ templates: [] })
      .mockResolvedValueOnce({ templates: [{ ...SUMMARY, archived_at: archivedAt }] })
      .mockResolvedValue({ templates: [SUMMARY] });
    api.get.mockResolvedValue({ ...DETAIL, archived_at: archivedAt });
    api.unarchive.mockResolvedValue(DETAIL);
    const wrapper = mountPage();
    await flushPromises();

    await wrapper.get("input[type=checkbox]").setValue(true);
    await flushPromises();
    expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ includeArchived: true }));
    expect(buttonByText(wrapper, "Archive")).toBeUndefined();

    await wrapper.get(".template-card").trigger("click");
    await flushPromises();
    const detailSpawn = wrapper.get<HTMLButtonElement>(".templates-detail .btn-primary");
    expect(detailSpawn.element.disabled).toBe(true);

    const enable = buttonByText(wrapper, "Enable")!;
    const enter = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
    expect(enable.element.dispatchEvent(enter)).toBe(true);
    await enable.trigger("click");
    const dialog = wrapper.get('[role="dialog"]');
    expect(dialog.text()).toContain("Enable template?");
    expect(api.unarchive).not.toHaveBeenCalled();
    await dialog.get(".btn-primary").trigger("click");
    await flushPromises();

    expect(api.unarchive).toHaveBeenCalledExactlyOnceWith("t1", 2);
    expect(api.archive).not.toHaveBeenCalled();
    expect(api.list).toHaveBeenCalledTimes(3);
    expect(wrapper.get(".template-card").classes()).not.toContain("is-archived");
    expect(buttonByText(wrapper, "Archive")).toBeDefined();
    expect(detailSpawn.element.disabled).toBe(false);
  });

  it("continues to archive active templates", async () => {
    api.list.mockResolvedValueOnce({ templates: [SUMMARY] }).mockResolvedValue({ templates: [] });
    api.archive.mockResolvedValue({ ...DETAIL, archived_at: "2026-11-19T00:00:00Z" });
    const wrapper = mountPage();
    await flushPromises();

    await buttonByText(wrapper, "Archive")!.trigger("click");
    const dialog = wrapper.get('[role="dialog"]');
    expect(dialog.text()).toContain("Archive template?");
    await dialog.get(".btn-danger").trigger("click");
    await flushPromises();

    expect(api.archive).toHaveBeenCalledExactlyOnceWith("t1", 2);
    expect(api.unarchive).not.toHaveBeenCalled();
    expect(wrapper.find(".template-card").exists()).toBe(false);
  });

  it("creates an agent in a project from a card", async () => {
    api.list.mockResolvedValue({ templates: [SUMMARY] });
    const wrapper = mountPage();
    await flushPromises();

    await buttonByText(wrapper, "Create agent")!.trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("Create agent from template");

    const forms = wrapper.findAll("form");
    await forms[forms.length - 1]!.trigger("submit");
    await flushPromises();

    const post = httpCalls.find((call) => call.method === "POST");
    expect(post?.path).toBe("/api/v1/projects/p1/agents");
    expect(post?.body).toMatchObject({
      expected_revision: 7,
      template_id: "t1",
      revision: 2,
      desired_state: "running",
    });
  });

  it("uses the same historical revision for detail, initial bindings and creation", async () => {
    const historic = { ...SUMMARY, revision: 1, is_latest: false };
    const historicalMember = workbenchMember("legacy", "0.2.0");
    api.list
      .mockResolvedValueOnce({ templates: [SUMMARY] })
      .mockResolvedValue({ templates: [historic, SUMMARY] });
    api.get.mockImplementation(async (_id, revision) =>
      revision === 1
        ? { ...DETAIL, revision: 1, is_latest: false, available_members: [historicalMember] }
        : { ...DETAIL, available_members: [workbenchMember("presentation", "0.3.0")] },
    );
    const wrapper = mountPage();
    await flushPromises();
    await wrapper.findAll("input[type=checkbox]")[1]!.setValue(true);
    await flushPromises();

    const oldCard = wrapper.findAll(".template-card")[0]!;
    await oldCard.trigger("click");
    await flushPromises();
    expect(wrapper.get(".templates-detail").text()).toContain("v1");
    await oldCard.get(".btn-primary").trigger("click");
    await flushPromises();

    expect(api.get.mock.calls).toEqual([
      ["t1", 1],
      ["t1", 1],
    ]);
    const bindings = wrapper.findAll<HTMLInputElement>(".spawn-members input");
    expect(bindings.map((input) => [input.element.value, input.element.checked])).toEqual([
      [historicalMember.member, true],
    ]);
    await wrapper.get(".spawn-form").trigger("submit");
    await flushPromises();
    const post = httpCalls.find((call) => call.method === "POST");
    expect(post?.body).toMatchObject({
      template_id: "t1",
      revision: 1,
      initial_bindings: [historicalMember.member],
    });
  });

  it("keeps mixed installed versions separate when editing a template", async () => {
    const members = [workbenchMember("legacy", "0.2.0"), workbenchMember("presentation", "0.3.0")];
    api.list.mockResolvedValue({ templates: [SUMMARY] });
    api.get.mockResolvedValue({ ...DETAIL, available_members: members });
    api.update.mockResolvedValue(DETAIL);
    const wrapper = mountPage();
    await flushPromises();

    await buttonByText(wrapper, "Edit")!.trigger("click");
    await flushPromises();
    const packages = wrapper.findAll<HTMLSelectElement>(".template-form-package select");
    expect(packages.map((select) => select.element.value)).toEqual([
      "acme.workbench@0.2.0",
      "acme.workbench@0.3.0",
    ]);
    await wrapper.get(".template-form").trigger("submit");
    await flushPromises();
    expect(api.update).toHaveBeenCalledWith(
      "t1",
      expect.objectContaining({ available_members: members }),
    );
  });
});
