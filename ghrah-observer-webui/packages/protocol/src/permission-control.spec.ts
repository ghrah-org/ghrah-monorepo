// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";

import cases from "./__fixtures__/permission-policy.json";
import { AgentConfigPatchSchema, PermissionPolicySchema } from "./permission-control.generated.js";

describe("permission control", () => {
  it.each(cases.valid)("accepts an authored policy %j", (policy) => {
    expect(PermissionPolicySchema.safeParse(policy).success).toBe(true);
  });

  it.each(cases.invalid)("rejects an invalid policy %j", (policy) => {
    expect(PermissionPolicySchema.safeParse(policy).success).toBe(false);
  });

  it("preserves omitted model fields in a patch", () => {
    const patch = {
      kind: "model",
      expected_revision: 2,
      model: { model_overrides: null },
    };
    expect(AgentConfigPatchSchema.parse(patch)).toEqual(patch);
    expect(AgentConfigPatchSchema.safeParse({ ...patch, model: {} }).success).toBe(false);
    expect(AgentConfigPatchSchema.safeParse({ ...patch, policy: {} }).success).toBe(false);
  });
});
