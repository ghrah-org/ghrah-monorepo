// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { HttpError } from "@ghrah/observer-core";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { beforeEach, expect, it, vi } from "vitest";
import PermissionPolicyPanel from "./permission-policy-panel.vue";

const api = vi.hoisted(() => ({
  config: vi.fn(),
  permissionPresets: vi.fn(),
  updateConfig: vi.fn(),
  explainPermission: vi.fn(),
}));
vi.mock("@ghrah/observer-core", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@ghrah/observer-core")>()),
  agentControlClient: () => api,
}));

function configuration(revision: number) {
  return {
    config: {
      permission: {
        authority_mode: "v2",
        saved_policy: { revision, policy: null },
        effective: {
          ceiling: ["/work"],
          scopes: [{ alias: "files", grant: ["/work/src"], effective: ["/work/src"] }],
          mode: "normal",
          policy_revision: revision,
        },
      },
      ability: { bound_tools: ["write_file"] },
    },
  };
}

function button(view: VueWrapper, label: string) {
  const item = view.findAll("button").find((candidate) => candidate.text() === label);
  if (!item) throw new Error(`Missing button: ${label}`);
  return item;
}

beforeEach(() => {
  vi.resetAllMocks();
  api.config.mockResolvedValue(configuration(5));
  api.permissionPresets.mockResolvedValue({
    presets: [
      { id: "standard", policy: { mode: "normal", default: "declaration", rules: [] } },
      { id: "read_only", policy: { mode: "read_only", default: "declaration", rules: [] } },
      { id: "full_access", policy: { mode: "full_access", default: "declaration", rules: [] } },
    ],
  });
  api.updateConfig.mockResolvedValue({ effective: "next_call", revision: 6 });
});

it("renders the configured scope and previews the saved policy", async () => {
  api.explainPermission.mockResolvedValue({
    decision: "deny",
    reason: "outside scope",
    policy_revision: 5,
    matched_rule_id: "rule-1",
  });
  const view = mount(PermissionPolicyPanel, {
    props: { agentId: "a1", projectId: "p1", writable: true },
  });
  await flushPromises();
  expect(view.text()).toContain("/work/src");
  expect(api.config).toHaveBeenCalledTimes(1);
  await view.get("form input").setValue("write_file");
  await view.get("form textarea").setValue('{"file_path":"note.txt"}');
  await view.get("form").trigger("submit");
  await flushPromises();
  expect(api.explainPermission).toHaveBeenCalledWith("a1", {
    tool_name: "write_file",
    arguments: { file_path: "note.txt" },
  });
  expect(view.text()).toContain("Matched rule rule-1");
  view.unmount();
});

it("preserves the ordered draft on conflict and saves with the reloaded revision", async () => {
  const view = mount(PermissionPolicyPanel, {
    props: { agentId: "a1", projectId: "p1", writable: true },
  });
  await flushPromises();
  await view.get("fieldset select").setValue("read_only");
  expect(view.text()).toContain("Strict read-only requires the execution sandbox");
  await button(view, "Add rule").trigger("click");
  await button(view, "Add rule").trigger("click");
  const rules = view.findAll(".permission-rule");
  await rules[0]!.get("input").setValue("read_file");
  await rules[1]!.get("input").setValue("write_file");
  await button(view, "Move down").trigger("click");
  api.updateConfig.mockRejectedValueOnce(
    new HttpError({
      status: 409,
      code: "conflict",
      message: "changed",
      detail: { revision: 6 },
    }),
  );
  await button(view, "Save policy").trigger("click");
  await flushPromises();
  expect(view.text()).toContain("revision 6");
  api.config.mockResolvedValue(configuration(6));
  await button(view, "Reload current revision").trigger("click");
  await flushPromises();
  await button(view, "Save policy").trigger("click");
  await flushPromises();
  expect(api.updateConfig.mock.calls[1]?.[1]).toMatchObject({
    kind: "permission.replace",
    expected_revision: 6,
    policy: { mode: "read_only", rules: [{ id: "rule-2" }, { id: "rule-1" }] },
  });
  await button(view, "Reset to deployment defaults").trigger("click");
  expect(api.updateConfig.mock.calls[2]?.[1]).toEqual({
    kind: "permission.reset",
    expected_revision: 6,
  });
  view.unmount();
});

it("requires a second confirmation to save full access", async () => {
  const view = mount(PermissionPolicyPanel, {
    props: { agentId: "a1", projectId: "p1", writable: true },
    global: {
      stubs: {
        ConfirmDialog: { template: "<button @click=\"$emit('confirm')\">Confirm full</button>" },
      },
    },
  });
  await flushPromises();
  await view.get("fieldset select").setValue("full_access");
  expect(view.text()).toContain("Changes may run immediately.");
  await button(view, "Save policy").trigger("click");
  expect(api.updateConfig).not.toHaveBeenCalled();
  await button(view, "Confirm full").trigger("click");
  expect(api.updateConfig.mock.calls[0]?.[1]).toMatchObject({
    kind: "permission.replace",
    policy: { mode: "full_access" },
  });
  view.unmount();
});

it("saves a directory override using the Workspace revision", async () => {
  const workspace = {
    revision: 11,
    override: null,
    mounts: [{ workspace_id: "repo", label: "Repository" }],
    current: "/work/repo",
    next_start: "/work/repo",
  };
  api.config.mockResolvedValue({ ...configuration(5), workspace });
  api.updateConfig.mockResolvedValue({
    kind: "workspace",
    revision: 12,
    effective: "next_start",
    workspace: {
      ...workspace,
      revision: 12,
      override: { workspace_id: "repo", subpath: "src" },
      next_start: "/work/repo/src",
    },
  });
  const view = mount(PermissionPolicyPanel, {
    props: { agentId: "a1", projectId: "p1", writable: true },
  });
  await flushPromises();
  const section = view.get("section section");
  await section.get("select").setValue("repo");
  await section.get("input").setValue("src");
  await button(view, "Save").trigger("click");
  await flushPromises();
  expect(api.updateConfig).toHaveBeenCalledWith("a1", {
    kind: "workspace",
    expected_revision: 11,
    override: { workspace_id: "repo", subpath: "src" },
  });
  expect(section.text()).toContain("Current run /work/repo");
  expect(section.text()).toContain("Next start /work/repo/src");
  view.unmount();
});
