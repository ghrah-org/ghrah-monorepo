import type { ObserverHost, ObserverSettingsPageScope } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { computed, defineComponent, h, nextTick, onBeforeUnmount, ref, watch } from "vue";
import { bindingView, profileView, resultView } from "./capabilities.ts";
import type { Endpoint, JsonObject, Profile, Provider, Resolved } from "./client.ts";
import { configApi, errorCode, explain } from "./client.ts";
import type { Draft } from "./forms.ts";
import { changes, endpointDraft, endpointFields, providerDraft, providerFields, providerReferences, typeSelect } from "./forms.ts";
import { revisionConflict, useRevisionConflict } from "./revision.ts";
import { connectionsStyles } from "./styles.ts";

const titles = { provider: "提供商", endpoint: "模型端点", capability: "能力表" } as const;
type Tab = keyof typeof titles;
type RecordRow = Provider | Endpoint;
const columns = {
  provider: ["名称", "提供方类型", "基础地址", "密钥"],
  endpoint: ["名称", "请求模型", "模型用途", "接口格式", "模型提供方"],
  capability: ["能力档案", "名称", "模型用途", "来源"],
};

export default defineComponent({
  inheritAttrs: false,
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ObserverSettingsPageScope>, required: true },
  },
  setup(props) {
    const api = configApi(props.host);
    const lifetime = new AbortController();
    const tab = ref<Tab>("provider");
    const providers = ref<Provider[]>([]);
    const endpoints = ref<Endpoint[]>([]);
    const profiles = ref<Profile[]>([]);
    const matchingProfiles = ref<Profile[]>([]);
    const profileFilter = ref("");
    const binding = ref<Profile | null>(null);
    const bindingError = ref("");
    const filteredProfiles = computed(() => {
      const needle = profileFilter.value.trim().toLowerCase();
      const selected = draft.value?.kind === "endpoint" ? draft.value.capabilities_key : "";
      return matchingProfiles.value.filter(({ model_key, display_name }) =>
        model_key === selected || model_key.toLowerCase().includes(needle) || display_name.toLowerCase().includes(needle));
    });
    const modelType = ref("");
    const query = ref("");
    const refresh = ref(0);
    const loading = ref(false);
    const pageError = ref("");
    const editor = ref<HTMLElement | null>(null);
    const drawer = ref(false);
    const draft = ref<Draft | null>(null);
    const original = ref<Draft | null>(null);
    const record = ref<RecordRow | null>(null);
    const profile = ref<Profile | null>(null);
    const resolved = ref<Resolved | null>(null);
    const pending = ref(false);
    const error = ref("");
    const notice = ref("");
    const confirm = ref<"discard" | "delete" | null>(null);
    const references = ref<string[] | null>(null);
    const conflict = useRevisionConflict(api);
    const dirty = computed(() => JSON.stringify(draft.value) !== JSON.stringify(original.value));
    let opener: HTMLElement | null = null;

    watch(dirty, (value) => props.scope.setDirty(value), { flush: "sync" });
    watch(pending, (value) => props.scope.setPending(value), { flush: "sync" });
    onBeforeUnmount(() => {
      lifetime.abort();
      props.scope.setDirty(false);
      props.scope.setPending(false);
    });

    watch([tab, modelType, query, refresh], async ([section, type, needle], _, onCleanup) => {
      const controller = new AbortController();
      onCleanup(() => controller.abort());
      const { signal } = controller;
      loading.value = true;
      pageError.value = "";
      try {
        await api.call("status", {}, signal);
        const filter: JsonObject = type ? { model_type: type } : {};
        if (section === "provider") {
          const rows = await api.all<Provider>("provider-list", {}, signal);
          if (!signal.aborted) providers.value = rows.sort((a, b) => a.name.localeCompare(b.name));
        } else if (section === "endpoint") {
          const rows = await api.all<Endpoint>("endpoint-list", filter, signal);
          if (!signal.aborted) endpoints.value = rows.sort((a, b) => a.name.localeCompare(b.name));
        } else {
          const rows = await api.all<Profile>("capability-list", { ...filter, query: needle.trim() }, signal);
          if (!signal.aborted) profiles.value = rows;
        }
      } catch (failure) {
        if (!signal.aborted) pageError.value = explain(failure);
      } finally {
        if (!signal.aborted) loading.value = false;
      }
    }, { immediate: true });

    watch(() => draft.value?.kind === "endpoint" ? draft.value.model_type : null,
      async (type, _, onCleanup) => {
        matchingProfiles.value = [];
        if (!type) return;
        const controller = new AbortController();
        onCleanup(() => controller.abort());
        try {
          const rows = await api.all<Profile>("capability-list", { model_type: type }, controller.signal);
          if (!controller.signal.aborted) matchingProfiles.value = rows;
        } catch (failure) {
          if (!controller.signal.aborted) error.value = explain(failure);
        }
      });

    watch(() => draft.value?.kind === "endpoint" ? draft.value.capabilities_key : null,
      async (key, _, onCleanup) => {
        binding.value = null;
        bindingError.value = "";
        if (!key) return;
        const controller = new AbortController();
        onCleanup(() => controller.abort());
        try {
          const row = await api.call<Profile>("capability-get", { model_key: key }, controller.signal);
          if (!controller.signal.aborted) binding.value = row;
        } catch (failure) {
          if (!controller.signal.aborted) bindingError.value = explain(failure);
        }
      });

    async function perform(action: (signal: AbortSignal) => Promise<void>) {
      if (pending.value) return;
      pending.value = true;
      error.value = "";
      try {
        await action(lifetime.signal);
      } catch (failure) {
        if (lifetime.signal.aborted) return;
        error.value = explain(failure);
        if (record.value && errorCode(failure) === "REVISION_CONFLICT") {
          conflict.reset(true);
          resolved.value = null;
          confirm.value = null;
          notice.value = "";
        }
      } finally {
        pending.value = false;
      }
    }

    function setDraft(value: Draft, row: RecordRow | null, edited = value) {
      original.value = { ...value };
      draft.value = edited;
      record.value = row;
    }

    async function readReferences(row: Provider, signal: AbortSignal) {
      references.value = null;
      const rows = await api.all<string>("provider-references", { id: row.id }, signal);
      if (!signal.aborted) references.value = rows.sort((a, b) => a.localeCompare(b));
    }

    function readLatest() {
      const row = record.value;
      if (!row) return;
      void perform(async (signal) => {
        const current = await conflict.read(row, signal);
        if (current && "provider_type" in current) await readReferences(current, signal);
      });
    }

    function applyLatest(keepEdits: boolean, preference?: "mine" | "latest") {
      const accepted = conflict.accept(original.value, draft.value, keepEdits, preference);
      if (!accepted) return;
      setDraft(accepted.current, accepted.row, accepted.next);
      error.value = "";
      refresh.value++;
    }

    function close() {
      drawer.value = false;
      profileFilter.value = "";
      draft.value = original.value = null;
      record.value = profile.value = resolved.value = null;
      confirm.value = null;
      conflict.reset();
      references.value = null;
      void nextTick(() => opener?.focus());
    }

    function requestClose() {
      if (pending.value) return;
      if (confirm.value) confirm.value = null;
      else if (dirty.value) confirm.value = "discard";
      else close();
    }

    function open(key?: string) {
      opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      drawer.value = true;
      notice.value = "";
      void nextTick(() => editor.value?.focus());
      void perform(async (signal) => {
        if (tab.value === "provider") {
          const row = key ? await api.call<Provider>("provider-get", { id: key }, signal) : null;
          if (signal.aborted) return;
          setDraft(providerDraft(row ?? undefined), row);
          if (row) await readReferences(row, signal);
        } else if (tab.value === "endpoint") {
          const rows = await api.all<Provider>("provider-list", {}, signal);
          const row = key ? await api.call<Endpoint>("endpoint-get", { id: key }, signal) : null;
          if (!signal.aborted) {
            providers.value = rows.sort((a, b) => a.name.localeCompare(b.name));
            setDraft(endpointDraft(row ?? undefined), row);
          }
        } else if (key) {
          const row = await api.call<Profile>("capability-get", { model_key: key }, signal);
          if (!signal.aborted) profile.value = row;
        }
      });
    }

    function save(event: Event) {
      event.preventDefault();
      if (!draft.value || pending.value || conflict.blocked.value) return;
      const kind = draft.value.kind;
      const previous = record.value;
      let config;
      try {
        config = changes(draft.value, original.value, previous === null);
      } catch (failure) {
        error.value = (failure as Error).message;
        return;
      }
      void perform(async (signal) => {
        const args: JsonObject = previous ? { config, id: previous.id, expected_revision: previous.revision } : { config };
        const action = kind + (previous ? "-update" : "-create");
        const row = await api.call<RecordRow>(action, args, signal);
        if (signal.aborted) return;
        setDraft("provider_type" in row ? providerDraft(row) : endpointDraft(row), row);
        resolved.value = null;
        notice.value = "已保存。";
        refresh.value++;
        if ("provider_type" in row) await readReferences(row, signal);
      });
    }

    function confirmDelete() {
      const row = record.value;
      if (!row) return;
      void perform(async (signal) => {
        if ("provider_type" in row) await readReferences(row, signal);
        if (!signal.aborted) confirm.value = "delete";
      });
    }

    function remove() {
      const row = record.value;
      if (!row || ("provider_type" in row && references.value?.length !== 0)) return;
      void perform(async (signal) => {
        const args = { id: row.id, expected_revision: row.revision };
        await api.call("provider_type" in row ? "provider-delete" : "endpoint-delete", args, signal);
        if (!signal.aborted) {
          close();
          notice.value = "已删除。";
          refresh.value++;
        }
      });
    }

    function preview() {
      const row = record.value;
      if (!row) return;
      void perform(async (signal) => {
        const result = await api.call<Resolved>("endpoint-resolve", { id: row.id }, signal);
        if (!signal.aborted) resolved.value = result;
      });
    }

    function switchTab(section: Tab) {
      if (section === tab.value) return;
      tab.value = section;
      modelType.value = query.value = "";
    }

    function table() {
      const rows = tab.value === "provider" ? providers.value.map((row) => ({
        key: row.id, values: [row.name, row.provider_type, row.base_url, row.api_key_configured ? "已配置" : "未配置"],
      })) : tab.value === "endpoint" ? endpoints.value.map((row) => ({
        key: row.id, values: [row.name, row.model_name, row.model_type, row.api_format, row.provider_name],
      })) : profiles.value.map((row) => ({
        key: row.model_key, values: [row.model_key, row.display_name, row.model_type, row.origin],
      }));
      if (loading.value) return h("p", { role: "status" }, "正在读取配置…");
      if (pageError.value) return h("p", { role: "alert" }, pageError.value);
      if (!rows.length) return h("p", { class: "connections-note" }, "没有符合条件的记录。");
      return h("div", { class: "connections-table-wrap" }, [
        h("table", { class: "connections-table", "aria-label": titles[tab.value] }, [
          h("thead", [h("tr", columns[tab.value].map((label) => h("th", { scope: "col" }, label)))]),
          h("tbody", rows.map(({ key, values }) => h("tr", { key, "aria-selected": record.value?.id === key, onClick: () => open(key) },
            values.map((value, index) => h("td", index === 0
              ? [h("button", { type: "button", onClick: (event: Event) => { event.stopPropagation(); open(key); } }, value)] : value))))),
        ]),
      ]);
    }

    function confirmation() {
      if (confirm.value === "discard") return h("section", { role: "alertdialog", "aria-label": "未保存的更改" }, [
        h("p", "关闭编辑将放弃未保存的更改。"),
        h("button", { type: "button", onClick: () => { confirm.value = null; } }, "继续编辑"),
        h("button", { type: "button", onClick: close }, "放弃更改"),
      ]);
      const linkedEndpoints = references.value ?? [];
      if (confirm.value === "delete") return h("section", { role: "alertdialog", "aria-label": "删除确认" }, [
        linkedEndpoints.length
          ? h("p", "以下模型端点仍在使用该提供方：" + linkedEndpoints.join("、"))
          : h("p", "删除「" + record.value?.name + "」？"),
        h("button", { type: "button", disabled: pending.value, onClick: () => { confirm.value = null; } }, "取消"),
        !linkedEndpoints.length && h("button", { type: "button", disabled: pending.value, onClick: remove }, "确认删除"),
      ]);
      return null;
    }

    function renderDrawer() {
      const value = draft.value;
      const row = record.value;
      return h("div", { class: "connections-drawer" }, [
        h("button", { class: "connections-drawer-backdrop", type: "button", tabindex: -1,
          "aria-label": "关闭详情背景", onClick: requestClose }),
        h("section", {
          ref: editor, tabindex: -1, class: "connections-form", role: "dialog", "aria-label": titles[tab.value] + "详情",
          onKeydown: (event: KeyboardEvent) => {
            if (event.key === "Escape") {
              event.preventDefault();
              event.stopPropagation();
              requestClose();
            }
          },
        }, [
          h("header", { class: "connections-form-head" }, [
            h("h2", row?.name ?? profile.value?.display_name ??
              (tab.value === "capability" ? "能力档案" : "新建" + titles[tab.value])),
            h("button", { type: "button", disabled: pending.value, onClick: requestClose }, "关闭详情"),
          ]),
          error.value && h("p", { role: "alert" }, error.value),
          notice.value && h("p", { role: "status" }, notice.value),
          pending.value && h("p", { role: "status" }, "正在处理…"),
          value && h("form", { onSubmit: save }, [
            h("fieldset", { disabled: pending.value || confirm.value !== null || conflict.blocked.value }, [
              ...(value.kind === "provider" ? providerFields(value, row as Provider | null)
                : endpointFields(value, row as Endpoint | null, providers.value, filteredProfiles.value, profileFilter.value,
                  (filter) => { profileFilter.value = filter; })),
              value.kind === "endpoint" && value.capabilities_key && bindingView(binding.value, bindingError.value),
              h("div", { class: "connections-toolbar" }, [
                h("button", { type: "submit", disabled: row !== null && !dirty.value }, "保存"),
                row && value.kind === "endpoint" &&
                  h("button", { type: "button", disabled: dirty.value, onClick: preview }, "解析预览"),
                row && h("button", { type: "button", onClick: confirmDelete }, "删除"),
              ]),
            ]),
          ]),
          conflict.blocked.value && !confirm.value &&
            revisionConflict(conflict.latest.value, dirty.value, pending.value, readLatest, applyLatest, conflict.optionConflicts.value),
          confirmation(),
          row && "provider_type" in row && !pending.value && providerReferences(references.value),
          resolved.value && resultView(resolved.value),
          profile.value && profileView(profile.value),
        ]),
      ]);
    }

    return () => h("div", { class: "connections" }, [
      h("style", connectionsStyles),
      h("div", { class: "connections-body", inert: drawer.value }, [
        h("p", { class: "connections-note" }, "这些设置写在本机的 Agentconf 数据库里，所有项目共用。"),
        h("div", { class: "connections-nav", role: "tablist", "aria-label": "连接类型" }, [
          h("button", { type: "button", role: "tab", "aria-selected": true }, "模型"),
          h("button", { type: "button", role: "tab", "aria-selected": false, disabled: true }, "MCP"),
        ]),
        h("div", { class: "connections-nav", role: "tablist", "aria-label": "模型配置分类" },
          (Object.keys(titles) as Tab[]).map((section) => h("button", {
            type: "button", role: "tab", "aria-selected": tab.value === section, onClick: () => switchTab(section),
          }, titles[section]))),
        h("div", { class: "connections-toolbar" }, [
          tab.value !== "capability" && h("button", {
            type: "button", disabled: loading.value || !!pageError.value, onClick: () => open(),
          }, "新建" + titles[tab.value]),
          h("button", { type: "button", disabled: loading.value, onClick: () => { refresh.value++; } }, "刷新"),
          tab.value !== "provider" && typeSelect(modelType.value, (value) => { modelType.value = value; }, true),
          tab.value === "capability" && h("label", { class: "connections-field" }, [
            "搜索能力档案", h("input", { type: "search", value: query.value,
              onInput: (event: Event) => { query.value = (event.target as HTMLInputElement).value; } }),
          ]),
        ]),
        !drawer.value && notice.value && h("p", { role: "status" }, notice.value),
        h("div", { class: "connections-workspace" }, [table()]),
      ]),
      drawer.value && renderDrawer(),
    ]);
  },
});
