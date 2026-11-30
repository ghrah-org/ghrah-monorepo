// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import QualityCreateDialog from "./quality-create-dialog.vue";

const ENDPOINTS = [
  {
    id: "e1",
    name: "glm-5.3",
    modelName: "glm-5.3",
    providerName: "provider",
    apiFormat: "openai.chat_completions",
  },
];

const SKILLS = [
  {
    ability: "research.research",
    identity: "research.research",
    version: "0.1.0",
    title: "research",
    skill: "research",
    origin: "installed",
  },
  {
    ability: "ghrah.ability-builder",
    identity: "ghrah.ability-builder",
    version: "0.1.1",
    title: "Ability Builder",
    skill: "ability-package-development-guide",
    origin: "builtin",
  },
];

function mountDialog() {
  return mount(QualityCreateDialog, {
    props: {
      endpoints: ENDPOINTS,
      skills: SKILLS,
      loading: false,
      submitting: false,
      submitError: null,
    },
  });
}

describe("QualityCreateDialog", () => {
  it("requires picking an ability/skill before submitting", async () => {
    const wrapper = mountDialog();
    await wrapper.find(".base-modal-footer .ui-button-primary").trigger("click");
    expect(wrapper.emitted("submit")).toBeUndefined();
    expect(wrapper.text()).toContain("Select an ability and a skill first.");
  });

  it("emits the ability identity, model endpoint and budgets", async () => {
    const wrapper = mountDialog();
    await wrapper.find(".quality-ability-row").trigger("click");
    await wrapper.find(".quality-skill-row").trigger("click");
    await wrapper.find(".base-modal-footer .ui-button-primary").trigger("click");

    expect(wrapper.emitted("submit")?.[0]?.[0]).toMatchObject({
      ability: "research.research",
      ability_version: "0.1.0",
      skill: "research",
      model_endpoint: "glm-5.3",
      max_turns: 12,
      max_tool_calls: 40,
      auto_start: false,
    });
  });

  it("filters abilities by keyword", async () => {
    const wrapper = mountDialog();
    await wrapper.find(".quality-picker-search input").setValue("builder");
    const items = wrapper.findAll(".quality-ability-row");
    expect(items).toHaveLength(1);
    expect(items[0].text()).toContain("ability-builder");
  });
});
