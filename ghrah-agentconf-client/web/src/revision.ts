import { h, ref } from "vue";
import type { configApi, Endpoint, Provider } from "./client.ts";
import type { Draft } from "./forms.ts";
import { endpointDraft, providerDraft } from "./forms.ts";
import { mergeConnectionOptions } from "./option-merge.ts";

type RecordRow = Provider | Endpoint;

function rebaseDraft(current: Draft, original: Draft, edited: Draft, preference?: "mine" | "latest") {
  if (current.kind !== original.kind || original.kind !== edited.kind) return { next: current, conflicts: [] };
  const oldFields: Record<string, string | boolean> = { ...original };
  const edits = Object.entries(edited).filter(([name, value]) => value !== oldFields[name]);
  const rebased = { ...current, ...Object.fromEntries(edits) };
  if (rebased.kind === "provider" && current.kind === "provider" && original.kind === "provider" && edited.kind === "provider") {
    const { options, conflicts } = mergeConnectionOptions(
      current.connection_options, original.connection_options, edited.connection_options, preference === "mine",
    );
    return { next: { ...rebased, connection_options: options }, conflicts };
  }
  if (rebased.kind === "endpoint" && original.kind === "endpoint" && edited.kind === "endpoint") {
    if (edited.model_type !== original.model_type) rebased.capabilities_key = edited.capabilities_key;
    if (edited.api_format !== original.api_format || edited.custom_format !== original.custom_format) {
      rebased.api_format = edited.api_format;
      rebased.custom_format = edited.custom_format;
    }
  }
  return { next: rebased, conflicts: [] };
}

export function useRevisionConflict(api: ReturnType<typeof configApi>) {
  const blocked = ref(false);
  const latest = ref<RecordRow | null>(null);
  const optionConflicts = ref<string[]>([]);

  function reset(conflict = false) {
    blocked.value = conflict;
    latest.value = null;
    optionConflicts.value = [];
  }

  async function read(row: RecordRow, signal: AbortSignal) {
    latest.value = null;
    optionConflicts.value = [];
    const action = "provider_type" in row ? "provider-get" : "endpoint-get";
    const current = await api.call<RecordRow>(action, { id: row.id }, signal);
    if (signal.aborted) return;
    latest.value = current;
    return current;
  }

  function accept(original: Draft | null, edited: Draft | null, keepEdits: boolean, preference?: "mine" | "latest") {
    const row = latest.value;
    if (!row || !original || !edited) return;
    const current = "provider_type" in row ? providerDraft(row) : endpointDraft(row);
    const { next, conflicts } = keepEdits ? rebaseDraft(current, original, edited, preference)
      : { next: current, conflicts: [] };
    if (conflicts.length && preference === undefined) {
      optionConflicts.value = conflicts;
      return;
    }
    reset();
    return { row, current, next };
  }

  return { blocked, latest, optionConflicts, reset, read, accept };
}

export function revisionConflict(
  current: RecordRow | null,
  dirty: boolean,
  pending: boolean,
  read: () => void,
  apply: (keepEdits: boolean, preference?: "mine" | "latest") => void,
  optionConflicts: string[],
) {
  const identity = current ? [["名称", current.name], ["修订", current.revision]] : [];
  const fields = !current ? [] : "provider_type" in current ? [
    ["提供方类型", current.provider_type], ["地址来源", current.base_url],
    ["密钥", current.api_key_configured ? "已配置" : "未配置"],
    ["连接选项", current.connection_options ? h("pre", JSON.stringify(current.connection_options, null, 2)) : "无法显示"],
  ] : [
    ["模型提供方", current.provider_name], ["请求模型", current.model_name],
    ["模型用途", current.model_type], ["接口格式", current.api_format],
    ["能力档案", current.capabilities_key ?? "未绑定"],
  ];
  return h("section", { class: "connections-capability-block", "aria-label": "修订冲突" }, [
    h("button", { type: "button", disabled: pending, onClick: read }, "读取最新配置"),
    current && h("div", { class: "connections-capability-block" }, [
      h("h3", "最新配置"),
      h("dl", { class: "connections-capabilities" },
        [...identity, ...fields].flatMap(([label, value]) => [h("dt", String(label)), h("dd", [value])])),
      h("div", { class: "connections-toolbar" }, [
        h("button", { type: "button", disabled: pending, onClick: () => apply(false) }, "使用最新配置"),
        dirty && !optionConflicts.length &&
          h("button", { type: "button", disabled: pending, onClick: () => apply(true) }, "保留我的修改"),
      ]),
      optionConflicts.length > 0 && h("section", { "aria-label": "连接选项冲突" }, [
        h("p", "以下选项可能被同时修改。请选择这些选项使用哪个版本，其他修改会合并。"),
        h("ul", optionConflicts.map((path) => h("li", { key: path }, path))),
        h("div", { class: "connections-toolbar" }, [
          h("button", { type: "button", disabled: pending, onClick: () => apply(true, "latest") }, "冲突项使用最新值"),
          h("button", { type: "button", disabled: pending, onClick: () => apply(true, "mine") }, "冲突项使用我的值"),
        ]),
      ]),
    ]),
  ]);
}
