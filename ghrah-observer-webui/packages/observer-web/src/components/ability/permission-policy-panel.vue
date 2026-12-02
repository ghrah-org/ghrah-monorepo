<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->
<script setup lang="ts">
import { agentControlClient, HttpError } from "@ghrah/observer-core";
import {
  PermissionPolicySchema,
  type AgentConfigPatch,
  type AgentConfigView,
  type AgentWorkspaceConfigView,
  type PermissionExplainView,
  type PermissionPolicy,
  type PermissionPresetsView,
} from "@ghrah/protocol";
import { computed, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import ConfirmDialog from "@/components/ui/confirm-dialog.vue";
import UiButton from "@/components/ui/button.vue";

const props = defineProps<{ projectId: string; agentId: string; writable: boolean }>();
const { t } = useI18n();
const config = ref<AgentConfigView | null>(null);
const workspace = ref<AgentWorkspaceConfigView | null>(null);
const mount = ref("");
const subpath = ref(".");
const workspaceBusy = ref(false);
const workspaceMessage = ref("");
const workspaceError = ref("");
const presets = ref<PermissionPresetsView["presets"]>([]);
const draft = ref<PermissionPolicy>({ mode: "normal", default: "declaration", rules: [] });
const busy = ref(false);
const message = ref("");
const problem = ref("");
const conflict = ref(false);
const confirmFull = ref(false);
const tool = ref("");
const args = ref("{}");
const explanation = ref<PermissionExplainView | null>(null);
const explainError = ref("");
const explaining = ref(false);
const summary = computed(() => config.value?.permission.effective);
const revision = computed(() => config.value?.permission.saved_policy?.revision);
const tools = computed(() => config.value?.ability.bound_tools ?? []);
const editable = computed(
  () => props.writable && revision.value !== undefined && !busy.value && !conflict.value,
);
const selectors = ["member", "path_prefix", "command_prefix"] as const;

function readError(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

function showWorkspace(value: AgentWorkspaceConfigView | null) {
  workspace.value = value;
  mount.value = value?.override?.workspace_id ?? "";
  subpath.value = value?.override?.subpath ?? ".";
}

async function saveWorkspace() {
  if (!workspace.value || workspaceBusy.value || !props.writable) return;
  workspaceBusy.value = true;
  workspaceMessage.value = "";
  workspaceError.value = "";
  try {
    const api = agentControlClient(props.projectId);
    const result = await api.updateConfig(props.agentId, {
      kind: "workspace",
      expected_revision: workspace.value.revision,
      override: mount.value
        ? { workspace_id: mount.value, subpath: subpath.value.trim() || "." }
        : null,
    });
    if (result.kind === "workspace") showWorkspace(result.workspace);
    workspaceMessage.value = t("assembly.workspace.saved");
  } catch (error) {
    workspaceError.value = readError(error);
    if (error instanceof HttpError && error.status === 409) {
      try {
        await load(true);
      } catch (reloadError) {
        workspaceError.value = readError(reloadError);
      }
    }
  } finally {
    workspaceBusy.value = false;
  }
}

async function load(keepDraft = false) {
  const result = await agentControlClient(props.projectId).config(props.agentId);
  config.value = result.config;
  showWorkspace(result.workspace ?? null);
  if (!keepDraft) {
    draft.value = PermissionPolicySchema.parse(result.config.permission.saved_policy?.policy ?? {});
  }
}

onMounted(async () => {
  busy.value = true;
  try {
    const api = agentControlClient(props.projectId);
    const [, available] = await Promise.all([load(), api.permissionPresets()]);
    presets.value = available.presets;
  } catch (error) {
    problem.value = readError(error);
  } finally {
    busy.value = false;
  }
});

function choosePreset(event: Event) {
  const id = (event.target as HTMLSelectElement).value;
  const preset = presets.value.find((item) => item.id === id);
  if (preset) draft.value = PermissionPolicySchema.parse(preset.policy);
}

function addRule() {
  let index = draft.value.rules.length + 1;
  while (draft.value.rules.some((rule) => rule.id === `rule-${index}`)) index += 1;
  draft.value.rules.push({
    id: `rule-${index}`,
    effect: "ask",
    match: { member: null, path_prefix: null, command_prefix: null },
  });
}

function moveRule(index: number, offset: number) {
  const rules = draft.value.rules;
  const rule = rules[index];
  const other = rules[index + offset];
  if (rule && other) {
    rules[index] = other;
    rules[index + offset] = rule;
  }
}

async function reloadAfterConflict() {
  busy.value = true;
  try {
    await load(conflict.value);
    if (!presets.value.length) {
      const available = await agentControlClient(props.projectId).permissionPresets();
      presets.value = available.presets;
    }
    conflict.value = false;
    problem.value = "";
  } catch (error) {
    problem.value = readError(error);
  } finally {
    busy.value = false;
  }
}

async function persist(reset = false, confirmed = false) {
  if (!editable.value || revision.value === undefined) return;
  const validated = PermissionPolicySchema.safeParse(draft.value);
  if (!reset && !validated.success) {
    problem.value = t("assembly.permission.invalidPolicy");
    return;
  }
  if (!reset && draft.value.mode === "full_access" && !confirmed) {
    confirmFull.value = true;
    return;
  }
  confirmFull.value = false;
  const change: AgentConfigPatch | null = reset
    ? { kind: "permission.reset", expected_revision: revision.value }
    : validated.success
      ? { kind: "permission.replace", expected_revision: revision.value, policy: validated.data }
      : null;
  if (!change) return;
  busy.value = true;
  problem.value = "";
  message.value = "";
  try {
    const result = await agentControlClient(props.projectId).updateConfig(props.agentId, change);
    if (config.value && result.kind !== "workspace" && result.permission) {
      config.value.permission.saved_policy = result.permission;
    }
    message.value = t(
      result.effective === "inactive"
        ? "assembly.permission.savedInactive"
        : "assembly.permission.saved",
    );
    await load();
  } catch (error) {
    if (error instanceof HttpError && error.status === 409) {
      conflict.value = true;
      const detail = error.detail as { revision?: number } | undefined;
      problem.value = t("assembly.permission.conflict", { revision: detail?.revision ?? "—" });
    } else {
      problem.value = readError(error);
    }
  } finally {
    busy.value = false;
  }
}

async function explain() {
  explaining.value = true;
  explanation.value = null;
  explainError.value = "";
  try {
    const parameters: unknown = JSON.parse(args.value);
    if (typeof parameters !== "object" || parameters === null || Array.isArray(parameters)) {
      throw new Error(t("assembly.permission.invalidArgs"));
    }
    explanation.value = await agentControlClient(props.projectId).explainPermission(props.agentId, {
      tool_name: tool.value.trim(),
      arguments: parameters as Record<string, unknown>,
    });
  } catch (error) {
    explainError.value = readError(error);
  } finally {
    explaining.value = false;
  }
}
</script>

<template>
  <section class="permission-policy space-y-4">
    <p v-if="problem" role="alert">{{ problem }}</p>
    <p v-if="message" role="status">{{ message }}</p>
    <UiButton
      v-if="conflict || (!config && !busy)"
      variant="secondary"
      @click="reloadAfterConflict"
    >
      {{ t("assembly.permission.reload") }}
    </UiButton>
    <section v-if="workspace" class="space-y-2">
      <h3>{{ t("assembly.workspace.title") }}</h3>
      <p>{{ t("assembly.workspace.current") }} {{ workspace.current ?? "—" }}</p>
      <p>{{ t("assembly.workspace.nextStart") }} {{ workspace.next_start ?? "—" }}</p>
      <fieldset v-if="writable" :disabled="workspaceBusy" class="space-y-2">
        <label>
          {{ t("assembly.workspace.mount") }}
          <select v-model="mount">
            <option value="">{{ t("assembly.workspace.inherit") }}</option>
            <option
              v-for="item in workspace.mounts"
              :key="item.workspace_id"
              :value="item.workspace_id"
            >
              {{ item.label }}
            </option>
          </select>
        </label>
        <label v-if="mount">
          {{ t("assembly.workspace.subpath") }}
          <input v-model="subpath" type="text" placeholder="." />
        </label>
        <UiButton variant="secondary" @click="saveWorkspace">{{ t("common.save") }}</UiButton>
      </fieldset>
      <p v-if="workspaceError" role="alert">{{ workspaceError }}</p>
      <p v-if="workspaceMessage" role="status">{{ workspaceMessage }}</p>
    </section>
    <template v-if="config">
      <div class="space-y-2">
        <p>
          {{
            t("assembly.permission.authority", { mode: config.permission.authority_mode ?? "—" })
          }}
        </p>
        <p>{{ t("assembly.permission.revision", { revision: revision ?? "—" }) }}</p>
        <template v-if="summary">
          <p>{{ t("assembly.permission.ceiling") }} {{ summary.ceiling.join(" · ") || "—" }}</p>
          <p>
            {{
              t("assembly.permission.effective", {
                mode: summary.mode,
                revision: summary.policy_revision,
              })
            }}
          </p>
          <ul>
            <li v-for="scope in summary.scopes" :key="scope.alias">
              <strong>{{ scope.alias }}</strong>
              {{ t("assembly.permission.granted") }} {{ scope.grant.join(" · ") || "—" }}
              {{ t("assembly.permission.roots") }} {{ scope.effective.join(" · ") || "—" }}
            </li>
          </ul>
        </template>
        <p v-else>
          {{
            t("assembly.permission.unavailable", {
              reason: config.permission.effective_unavailable ?? "—",
            })
          }}
        </p>
      </div>
      <fieldset :disabled="!editable" class="space-y-2">
        <div class="flex flex-wrap gap-3">
          <label>
            {{ t("assembly.permission.preset") }}
            <select
              :value="draft.mode === 'normal' ? 'standard' : draft.mode"
              @change="choosePreset"
            >
              <option v-for="preset in presets" :key="preset.id" :value="preset.id">
                {{ preset.id }}
              </option>
            </select>
          </label>
          <label>
            {{ t("assembly.permission.fallback") }}
            <select v-model="draft.default">
              <option value="declaration">{{ t("assembly.permission.declaration") }}</option>
              <option value="deny">{{ t("assembly.permission.effect.deny") }}</option>
            </select>
          </label>
        </div>
        <p v-if="draft.mode === 'read_only'" role="status">
          {{ t("assembly.permission.readOnly") }}
        </p>
        <p v-if="draft.mode === 'full_access'" role="alert">
          {{ t("assembly.permission.fullAccess") }}
        </p>
        <div v-for="(rule, index) in draft.rules" :key="rule.id" class="permission-rule">
          <label v-for="selector in selectors" :key="selector">
            {{ t(`assembly.permission.${selector}`) }}
            <input
              :value="rule.match[selector] ?? ''"
              @input="rule.match[selector] = ($event.target as HTMLInputElement).value || null"
            />
          </label>
          <label>
            {{ t("assembly.permission.action") }}
            <select v-model="rule.effect">
              <option v-for="effect in ['allow', 'ask', 'deny']" :key="effect" :value="effect">
                {{ t(`assembly.permission.effect.${effect}`) }}
              </option>
            </select>
          </label>
          <UiButton variant="secondary" :disabled="index === 0" @click="moveRule(index, -1)">{{
            t("assembly.permission.up")
          }}</UiButton>
          <UiButton
            variant="secondary"
            :disabled="index === draft.rules.length - 1"
            @click="moveRule(index, 1)"
            >{{ t("assembly.permission.down") }}</UiButton
          >
          <UiButton variant="danger" @click="draft.rules.splice(index, 1)">{{
            t("assembly.permission.remove")
          }}</UiButton>
        </div>
        <div class="flex flex-wrap gap-2">
          <UiButton variant="secondary" @click="addRule">{{
            t("assembly.permission.add")
          }}</UiButton>
          <UiButton variant="primary" @click="persist()">{{
            t("assembly.permission.save")
          }}</UiButton>
          <UiButton variant="secondary" @click="persist(true)">{{
            t("assembly.permission.reset")
          }}</UiButton>
        </div>
      </fieldset>
      <form class="space-y-2" @submit.prevent="explain">
        <p>{{ t("assembly.permission.savedPolicyOnly") }}</p>
        <label class="block">
          {{ t("assembly.permission.tool") }}
          <input v-model="tool" list="permission-policy-tools" required />
          <datalist id="permission-policy-tools">
            <option v-for="name in tools" :key="name" :value="name" />
          </datalist>
        </label>
        <label class="block">
          {{ t("assembly.permission.arguments") }}
          <textarea v-model="args" rows="3" class="block w-full" />
        </label>
        <UiButton type="submit" variant="secondary" :disabled="explaining">{{
          t("assembly.permission.explain")
        }}</UiButton>
        <p v-if="explainError" role="alert">{{ explainError }}</p>
        <div v-if="explanation" role="status">
          <strong>{{ t(`assembly.permission.effect.${explanation.decision}`) }}</strong>
          <p>{{ explanation.reason }}</p>
          <p>{{ t("assembly.permission.revision", { revision: explanation.policy_revision }) }}</p>
          <p v-if="explanation.matched_rule_id">
            {{ t("assembly.permission.matched", { rule: explanation.matched_rule_id }) }}
          </p>
        </div>
      </form>
    </template>
    <ConfirmDialog
      v-if="confirmFull"
      :title="t('assembly.permission.confirmFull')"
      :message="t('assembly.permission.fullAccess')"
      danger
      @confirm="persist(false, true)"
      @cancel="confirmFull = false"
    />
  </section>
</template>

<style scoped>
.permission-rule {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 0.5rem;
  padding: 0.5rem;
  border: 1px solid var(--ui-panel-border);
}

.permission-policy input,
.permission-policy select,
.permission-policy textarea {
  background: var(--ui-panel);
  color: inherit;
  border: 1px solid var(--ui-panel-border);
  padding: 0.25rem 0.375rem;
}
</style>
