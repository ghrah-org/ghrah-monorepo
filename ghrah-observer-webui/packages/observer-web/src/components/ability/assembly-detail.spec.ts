// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import {
  AbilityConflictError,
  HttpError,
  setAbilityControlClientFactory,
  setAgentControlClientFactory,
  useAbilityAdminStore,
  useAbilityPackagesStore,
  useConnectionStore,
  useProjectsStore,
} from "@ghrah/observer-core";
import {
  AbilityAdminViewSchema,
  AbilityApiStatusSchema,
  AbilityChangesPageSchema,
  AbilityGrantViewSchema,
  AbilityPackageGroupsViewSchema,
  AbilityTreeViewSchema,
  AgentAdminViewSchema,
  AgentDeletedViewSchema,
} from "@ghrah/protocol";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AssemblyDetail from "./assembly-detail.vue";

const turnAbort = vi.fn();

vi.mock("@/composables/useObserver", () => ({
  useObserver: () => ({ turnAbort, error: { value: null } }),
}));

const PROJECT_ID = "p1";
const AGENT_ID = "a1";

const status = AbilityApiStatusSchema.parse({
  ability_source: "builtin",
  features: {
    tree: true,
    grants_write: true,
    versions_read: false,
    versions_write: false,
    packages_read: false,
    packages_install: false,
    surface_write: false,
  },
});

const adminView = AbilityAdminViewSchema.parse({
  project_id: PROJECT_ID,
  agent_id: AGENT_ID,
  revision: 1,
  lifecycle: { state: "running", requires_respawn: false, pending_reasons: [] },
  grants: [],
  surface: { current_runtime: [], pending_respawn: { added: [], removed: [] } },
});

const treeView = AbilityTreeViewSchema.parse({
  project_id: PROJECT_ID,
  agent_id: AGENT_ID,
  run_id: "run-1",
  revision: 1,
  abilities: [],
  bound_tools: [],
});

interface AgentViewOptions {
  desired?: "running" | "stopped";
  availability?: "online" | "offline" | "unknown";
  busy?: boolean | null;
  version?: number;
}

function agentView(options: AgentViewOptions = {}) {
  const desired = options.desired ?? "running";
  const availability = options.availability ?? "online";
  return AgentAdminViewSchema.parse({
    project_id: PROJECT_ID,
    specification: {
      agent_id: AGENT_ID,
      name: "Coder",
      presentation: {},
      desired_state: desired,
      runtime_status: availability === "online" ? "running" : "stopped",
      project_version: options.version ?? 5,
    },
    runtime: {
      availability,
      incarnation_id: availability === "online" ? "i1" : null,
      busy: options.busy ?? false,
    },
  });
}

function stoppedView() {
  return agentView({ desired: "stopped", availability: "offline" });
}

function setProject() {
  useProjectsStore().setProjectsFromList([
    {
      project_id: PROJECT_ID,
      name: "Project One",
      archived_at: null,
      version: 5,
      agents: [
        {
          agent_id: AGENT_ID,
          name: "Coder",
          desired_state: "running",
          runtime_status: "running",
        },
      ],
    } as never,
  ]);
}

function setAbilityClient(overrides: Record<string, unknown> = {}) {
  setAbilityControlClientFactory(
    () =>
      ({
        status: async () => status,
        admin: async () => adminView,
        tree: async () => treeView,
        changes: async () =>
          AbilityChangesPageSchema.parse({ changes: [], next_after_seq: 0, has_more: false }),
        ...overrides,
      }) as never,
  );
}

function setAgentClient(overrides: Record<string, unknown> = {}) {
  const client = {
    get: vi.fn(async () => agentView()),
    setDesiredState: vi.fn(async (_agentId: string, state: "running" | "stopped") =>
      state === "running" ? agentView() : stoppedView(),
    ),
    delete: vi.fn(async () =>
      AgentDeletedViewSchema.parse({
        project_id: PROJECT_ID,
        agent_id: AGENT_ID,
        project_version: 6,
      }),
    ),
    ...overrides,
  };
  setAgentControlClientFactory(() => client as never);
  return client;
}

async function mountDetail() {
  const wrapper = mount(AssemblyDetail, {
    props: { projectId: PROJECT_ID, agentId: AGENT_ID },
  });
  await flushPromises();
  return wrapper;
}

function buttonByText(wrapper: ReturnType<typeof mount>, text: string) {
  return wrapper.findAll("button").filter((button) => button.text() === text);
}

function enableGrants() {
  useAbilityPackagesStore().status = AbilityApiStatusSchema.parse({
    ability_source: "builtin",
    features: { tree: true, grants_write: true, packages_read: true },
  });
}

function packageGroups(granted = false) {
  const selected = { committed: true, selected: true };
  return AbilityPackageGroupsViewSchema.parse({
    scope: "agent",
    project_id: PROJECT_ID,
    agent_id: AGENT_ID,
    installed_available: true,
    groups: [
      {
        name: "fs",
        full_name: "ghrah.fs",
        title: "Filesystem",
        versions: [
          {
            origin: "builtin",
            operations: ["read_file", "list_directory", "internal_only"],
            grantable_operations: ["read_file", "list_directory"],
            path_operations: ["read_file", "list_directory"],
            default_allowed_roots: ["/project/checkout"],
            skills: ["guide"],
            project: { ...selected, instance_id: "ghrah-fs", digest: "sha256:fs" },
            agent: { granted, alias: granted ? "fs" : null },
          },
        ],
      },
      {
        name: "dev",
        full_name: "external.dev",
        versions: [
          { version: "1.1.0", origin: "installed", project: { committed: false } },
          { version: "1.2.0", origin: "installed", is_latest: true, project: { committed: false } },
        ],
      },
      {
        name: "old",
        full_name: "external.old",
        versions: [{ project: { committed: true, instance_id: "external-old" } }],
      },
      {
        name: "empty",
        full_name: "external.empty",
        versions: [
          { project: { ...selected, instance_id: "external-empty" }, agent: { granted: false } },
        ],
      },
    ],
  });
}

const fileGrant = AbilityGrantViewSchema.parse({
  alias: "fs",
  instance_id: "ghrah-fs",
  instance_revision: 1,
  version_digest: "sha256:fs",
  definition_digest: "sha256:fs",
  members: ["read_file"],
  content: ["skill/guide"],
  revision: 2,
  source: "admin",
});

describe("AssemblyDetail ability grants", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    setProject();
    enableGrants();
    setAgentClient();
  });

  afterEach(() => {
    setAbilityControlClientFactory(null);
    setAgentControlClientFactory(null);
  });

  it("adds selected tools and skills, shows the pending restart, and clears it once active", async () => {
    let saved = false;
    let active = false;
    const putGrant = vi.fn(async () => {
      saved = true;
      return { revision: 2, view: treeView };
    });
    const readGroups = vi.fn(async () => packageGroups(saved));
    setAbilityClient({
      agentPackageGroups: readGroups,
      admin: async () =>
        !saved
          ? adminView
          : AbilityAdminViewSchema.parse({
              ...adminView,
              revision: active ? 3 : 2,
              grants: [fileGrant],
              lifecycle: { state: "running", requires_respawn: !active },
              surface: {
                current_runtime: active ? ["read_file"] : ["session_info"],
                pending_respawn: { added: active ? [] : ["read_file"], removed: [] },
              },
            }),
      putGrant,
    });
    const wrapper = await mountDetail();
    await buttonByText(wrapper, "Grants")[0]!.trigger("click");
    await wrapper.get(".assembly-grant-add").trigger("click");
    await flushPromises();
    const dialog = wrapper.get('[role="dialog"]');
    expect(dialog.text()).toContain("This package has not been committed to the project.");
    expect(dialog.text()).toContain("The project has no selected version for this package.");
    expect(dialog.text()).toContain("This version has no grantable tools or skills.");
    expect(dialog.findAll("input:disabled")).toHaveLength(3);
    await dialog.get('input[value="ghrah.fs"]').setValue(true);
    expect(dialog.text()).toContain("deployment’s configured file sandbox roots");
    expect(dialog.text()).toContain("/project/checkout");
    expect(dialog.find('input[value="internal_only"]').exists()).toBe(false);
    expect(dialog.findAll("input:checked")).toHaveLength(4);
    await dialog.get('input[value="list_directory"]').setValue(false);
    await dialog.get(".add-grant-submit").trigger("click");
    await flushPromises();
    expect(putGrant).toHaveBeenCalledExactlyOnceWith(
      AGENT_ID,
      expect.objectContaining({
        alias: "fs",
        instance_id: "ghrah-fs",
        members: ["read_file"],
        skills: [{ key: "guide", body: true, assets: null, references: null, scripts: null }],
        allowed_roots: [],
        expected_revision: 1,
        whole_container: false,
      }),
    );
    expect(readGroups).toHaveBeenCalledTimes(2);
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false);
    expect(wrapper.get('[aria-selected="true"]').text()).toBe("Grants");
    expect(wrapper.text()).toContain("Grant saved for fs.");
    expect(wrapper.get(".respawn-banner").text()).toContain("Pending add: read_file");

    active = true;
    await useAbilityAdminStore().markStale(PROJECT_ID, AGENT_ID);
    expect(wrapper.get(".respawn-banner").text()).not.toContain("Pending add");
    wrapper.unmount();
  });

  it("preselects the version row and refreshes a conflict without replacing the occupied alias", async () => {
    let occupied = false;
    const putGrant = vi.fn(async () => {
      occupied = true;
      throw new AbilityConflictError(
        new HttpError({ status: 409, code: "conflict", message: "stale" }),
      );
    });
    setAbilityClient({
      agentPackageGroups: async () => packageGroups(),
      admin: async () =>
        !occupied
          ? adminView
          : AbilityAdminViewSchema.parse({
              ...adminView,
              revision: 2,
              grants: [{ ...fileGrant, instance_id: "another-instance" }],
            }),
      putGrant,
    });
    const wrapper = await mountDetail();
    await buttonByText(wrapper, "Versions")[0]!.trigger("click");
    await flushPromises();
    await wrapper.get(".assembly-version-add").trigger("click");
    const dialog = wrapper.get('[role="dialog"]');
    expect(dialog.get('input[value="ghrah.fs"]').element).toHaveProperty("checked", true);
    await dialog.get(".add-grant-submit").trigger("click");
    await flushPromises();
    expect(dialog.text()).toContain("Review the refreshed selection");
    expect(dialog.text()).toContain("Another instance uses this alias");
    expect(dialog.get(".add-grant-submit").attributes("disabled")).toBeDefined();
    expect(putGrant).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it("folds committed versions, retries the package read and only reads the tree once", async () => {
    const tree = vi.fn(async () => treeView);
    const groups = packageGroups();
    const group = groups.groups[0]!;
    group.versions.push({
      ...group.versions[0]!,
      version: "0.9.0",
      project: { ...group.versions[0]!.project!, selected: false, digest: "sha256:old" },
    });
    const readGroups = vi
      .fn(async () => groups)
      .mockRejectedValueOnce(
        new HttpError({ status: 403, code: "access_denied", message: "denied" }),
      );
    setAbilityClient({ tree, agentPackageGroups: readGroups });
    const wrapper = await mountDetail();
    await buttonByText(wrapper, "Versions")[0]!.trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("You do not have access");
    await buttonByText(wrapper, "Retry")[0]!.trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("Packages outside this project");
    expect(wrapper.text()).toContain("1.2.0");
    expect(wrapper.text()).not.toContain("1.1.0");
    const history = wrapper.findAll("details").find((item) => item.text().includes("0.9.0"));
    expect(history?.get("summary").text()).toContain("1 additional committed versions");
    expect(history?.attributes("open")).toBeUndefined();
    await buttonByText(wrapper, "Tools")[0]!.trigger("click");
    await buttonByText(wrapper, "Versions")[0]!.trigger("click");
    await flushPromises();
    expect(tree).toHaveBeenCalledTimes(1);
    expect(readGroups).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it("keeps selected members when a path root is missing and a non-path skill can be granted", async () => {
    const groups = packageGroups();
    groups.groups[0]!.versions[0]!.default_allowed_roots = [];
    const putGrant = vi.fn(async () => ({ revision: 2, view: null }));
    setAbilityClient({ agentPackageGroups: async () => groups, putGrant });
    const wrapper = await mountDetail();
    await buttonByText(wrapper, "Versions")[0]!.trigger("click");
    await flushPromises();
    await wrapper.get(".assembly-version-add").trigger("click");
    const dialog = wrapper.get('[role="dialog"]');
    expect(dialog.get(".add-grant-submit").attributes("disabled")).toBeDefined();
    await dialog.get('input[value="read_file"]').setValue(false);
    await dialog.get('input[value="list_directory"]').setValue(false);
    await dialog.get(".add-grant-submit").trigger("click");
    await flushPromises();
    expect(putGrant).toHaveBeenCalledExactlyOnceWith(
      AGENT_ID,
      expect.objectContaining({ members: [], skills: [expect.objectContaining({ key: "guide" })] }),
    );
    wrapper.unmount();
  });

  it("asks before revoking a grant or unbinding a tool and localizes the grant source", async () => {
    const revokeGrant = vi.fn(async () => ({ revision: 2, view: treeView }));
    const unbindTool = vi.fn(async () => ({ revision: 2, view: treeView }));
    setAbilityClient({
      admin: async () =>
        AbilityAdminViewSchema.parse({
          ...adminView,
          grants: [fileGrant],
          bound_tools: [
            { name: "read_file", alias: "fs", member: "read_file", grant_revision: 2, revision: 1 },
          ],
        }),
      agentPackageGroups: async () => packageGroups(true),
      revokeGrant,
      unbindTool,
    });
    const wrapper = await mountDetail();
    await buttonByText(wrapper, "Grants")[0]!.trigger("click");
    expect(wrapper.text()).toContain("Source Administrator");
    await buttonByText(wrapper, "Revoke grant")[0]!.trigger("click");
    expect(revokeGrant).not.toHaveBeenCalled();
    await buttonByText(wrapper, "Cancel")[0]!.trigger("click");
    await buttonByText(wrapper, "Tools")[0]!.trigger("click");
    const tool = wrapper.get(".tool-selector input");
    await tool.setValue(false);
    expect(unbindTool).not.toHaveBeenCalled();
    expect(tool.element).toHaveProperty("checked", true);
    await buttonByText(wrapper, "Confirm")[0]!.trigger("click");
    await flushPromises();
    expect(unbindTool).toHaveBeenCalledExactlyOnceWith(AGENT_ID, {
      tool_name: "read_file",
      expected_revision: 1,
    });
    wrapper.unmount();
  });
});

describe("AssemblyDetail lifecycle actions", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    useConnectionStore().setConnected();
    setProject();
    setAbilityClient();
    turnAbort.mockReset();
    turnAbort.mockResolvedValue({ success: true, data: { aborted: true } });
  });

  afterEach(() => {
    setAbilityControlClientFactory(null);
    setAgentControlClientFactory(null);
  });

  it("reads and conditionally saves the stopped agent's model endpoint", async () => {
    const model = {
      project_id: PROJECT_ID,
      agent_id: AGENT_ID,
      project_version: 5,
      endpoint_name: "original",
      endpoints: ["original", "new"],
      editable: true,
    };
    const save = vi.fn(async () => ({ ...model, endpoint_name: "new" }));
    setAgentClient({
      get: vi.fn(async () => stoppedView()),
      modelEndpoint: vi.fn(async () => model),
      setModelEndpoint: save,
    });
    const wrapper = await mountDetail();
    const details = wrapper.get<HTMLDetailsElement>("details");
    details.element.open = true;
    await details.trigger("toggle");
    await flushPromises();
    const select = details.get<HTMLSelectElement>("select");
    expect(select.element.value).toBe("original");
    await select.setValue("new");
    await details.get("form").trigger("submit");
    await flushPromises();
    expect(save).toHaveBeenCalledWith(AGENT_ID, {
      endpoint_name: "new",
      expected_endpoint_name: "original",
      expected_revision: 5,
    });
    expect(details.text()).toContain("It will apply at the next start.");
    wrapper.unmount();
  });

  it("shows the agent identity and a stop action while it is online", async () => {
    setAgentClient();
    const wrapper = await mountDetail();

    const identity = wrapper.get(".assembly-agent-identity").text();
    expect(identity).toContain("Coder");
    expect(identity).toContain(AGENT_ID);
    expect(identity).toContain("Running requested");
    expect(identity).toContain("Online");
    expect(wrapper.find(".assembly-agent-stop").exists()).toBe(true);
    expect(wrapper.find(".assembly-agent-start").exists()).toBe(false);
    wrapper.unmount();
  });

  it("turns into a start action once the agent is stopped", async () => {
    setAgentClient({ get: vi.fn(async () => stoppedView()) });
    const wrapper = await mountDetail();

    expect(wrapper.find(".assembly-agent-stop").exists()).toBe(false);
    expect(wrapper.find(".assembly-agent-start").exists()).toBe(true);
    expect(wrapper.get(".assembly-agent-identity").text()).toContain("Stopped requested");
    wrapper.unmount();
  });

  it("asks before stopping and declares the desired state", async () => {
    const client = setAgentClient({
      // 动作后的补读必须读到停止态，否则条上会回跳成在线（服务端此时已是停止态）。
      get: vi.fn().mockResolvedValueOnce(agentView()).mockResolvedValue(stoppedView()),
    });
    const wrapper = await mountDetail();

    await wrapper.get(".assembly-agent-stop").trigger("click");
    expect(wrapper.text()).toContain("Stop Coder?");
    const confirm = buttonByText(wrapper, "Stop").at(-1);
    expect(confirm).toBeDefined();
    await confirm!.trigger("click");
    await flushPromises();

    expect(client.setDesiredState).toHaveBeenCalledWith(AGENT_ID, "stopped", 5);
    expect(wrapper.text()).toContain("Stopped; desired state is stopped.");
    expect(wrapper.find(".assembly-agent-start").exists()).toBe(true);
    wrapper.unmount();
  });

  it("starts an offline agent without a confirmation", async () => {
    const client = setAgentClient({ get: vi.fn(async () => stoppedView()) });
    const wrapper = await mountDetail();

    await wrapper.get(".assembly-agent-start").trigger("click");
    await flushPromises();

    expect(client.setDesiredState).toHaveBeenCalledWith(AGENT_ID, "running", 5);
    expect(wrapper.text()).toContain("Started; assembling.");
    wrapper.unmount();
  });

  it("blocks deletion while the agent is processing messages", async () => {
    setAgentClient({
      get: vi.fn(async () => agentView({ busy: true })),
    });
    const wrapper = await mountDetail();

    expect(wrapper.text()).toContain("Processing");
    const remove = wrapper.get(".assembly-agent-delete");
    expect(remove.attributes("disabled")).toBeDefined();
    wrapper.unmount();
  });

  it("picks up the processing state without a manual refresh", async () => {
    vi.useFakeTimers();
    try {
      let view = agentView({ busy: false });
      setAgentClient({ get: vi.fn(async () => view) });
      const wrapper = await mountDetail();
      expect(wrapper.find(".assembly-agent-busy").exists()).toBe(false);

      view = agentView({ busy: true });
      vi.advanceTimersByTime(2000);
      await flushPromises();
      expect(wrapper.find(".assembly-agent-busy").exists()).toBe(true);
      expect(wrapper.get(".assembly-agent-delete").attributes("disabled")).toBeDefined();

      view = agentView({ busy: false });
      vi.advanceTimersByTime(2000);
      await flushPromises();
      expect(wrapper.find(".assembly-agent-busy").exists()).toBe(false);
      expect(wrapper.get(".assembly-agent-delete").attributes("disabled")).toBeUndefined();
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("deletes after a strong confirmation and emits the deleted event", async () => {
    const client = setAgentClient();
    const wrapper = await mountDetail();

    await wrapper.get(".assembly-agent-delete").trigger("click");
    expect(wrapper.text()).toContain("Delete Coder?");
    await buttonByText(wrapper, "Delete").at(-1)!.trigger("click");
    await flushPromises();

    expect(client.delete).toHaveBeenCalledWith(AGENT_ID, 5);
    expect(wrapper.emitted("deleted")).toHaveLength(1);
    expect(wrapper.text()).toContain("Agent deleted; history kept.");
    wrapper.unmount();
  });

  it("maps a busy deletion rejection to an actionable message", async () => {
    setAgentClient({
      delete: vi.fn(async () => {
        throw new HttpError({ code: "agent_busy", status: 409, message: "agent is busy" });
      }),
    });
    const wrapper = await mountDetail();

    await wrapper.get(".assembly-agent-delete").trigger("click");
    await buttonByText(wrapper, "Delete").at(-1)!.trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("The agent is processing messages. Try again later.");
    expect(wrapper.emitted("deleted")).toBeUndefined();
    wrapper.unmount();
  });

  it("maps a version conflict on stop to a refresh hint", async () => {
    setAgentClient({
      setDesiredState: vi.fn(async () => {
        throw new HttpError({ code: "conflict", status: 409, message: "version changed" });
      }),
    });
    const wrapper = await mountDetail();

    await wrapper.get(".assembly-agent-stop").trigger("click");
    await buttonByText(wrapper, "Stop").at(-1)!.trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("The project changed. Refresh and try again.");
    wrapper.unmount();
  });

  it("aborts the current turn and reports the outcome", async () => {
    const client = setAgentClient();
    const wrapper = await mountDetail();
    const readsBefore = client.get.mock.calls.length;

    await wrapper.get(".assembly-agent-abort").trigger("click");
    await flushPromises();
    // nudgeControl 的首个补读是 0ms setTimeout：等一拍宏任务再断言。
    await new Promise((resolve) => setTimeout(resolve, 10));
    await flushPromises();
    expect(turnAbort).toHaveBeenCalledWith({
      projectId: PROJECT_ID,
      agentId: AGENT_ID,
      agentName: "Coder",
    });
    // 中断只改轮次与运行态、不改项目版本：必须主动补读一次，条上状态才会更新。
    expect(client.get.mock.calls.length).toBeGreaterThan(readsBefore);
    expect(wrapper.text()).toContain("Current turn aborted.");

    turnAbort.mockResolvedValue({ success: false, error: "turn_not_found" });
    await wrapper.get(".assembly-agent-abort").trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("No turn is in progress.");
    wrapper.unmount();
  });

  it("shows the runtime read failure without breaking the bar", async () => {
    setAgentClient({
      get: vi.fn(async () => {
        throw new HttpError({ code: "capability_unavailable", status: 503, message: "disabled" });
      }),
    });
    const wrapper = await mountDetail();

    expect(wrapper.text()).toContain("The observer control plane is disabled.");
    expect(wrapper.get(".assembly-agent-identity").text()).toContain("Coder");
    expect(wrapper.get(".assembly-agent-identity").text()).toContain("Runtime unavailable");
    wrapper.unmount();
  });
});
