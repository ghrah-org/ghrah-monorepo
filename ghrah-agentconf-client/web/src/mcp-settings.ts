import type { ObserverHost, ObserverSettingsPageScope } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { computed, defineComponent, h, nextTick, onBeforeUnmount, ref, watch } from "vue";
import type { JsonObject } from "./client.ts";
import { configApi, errorCode, explain } from "./client.ts";
import { input } from "./forms.ts";
import type { McpDraft, McpIdentity, McpProvider, McpRow, McpServer } from "./mcp-forms.ts";
import { authLabel, mcpChanges, mcpFields, providerDraft, select, serverDraft } from "./mcp-forms.ts";

const titles = { "mcp-server": "MCP 服务", "mcp-provider": "MCP 提供商" } as const;
type Tab = keyof typeof titles;
type Reference = McpIdentity & { transport: string };

function resourceFacts(row: McpRow) {
  const values: [string, string | number][] = [["名称", row.name], ["修订", row.revision]];
  if ("transport" in row) {
    values.push(["传输方式", row.transport], ["认证方式", authLabel(row.auth.mode)]);
    if (row.settings?.url_origin) values.push(["地址来源", row.settings.url_origin]);
    if (row.auth.provider_name) values.push(["MCP 提供商", row.auth.provider_name]);
    if (row.auth.binding_mode) values.push(["绑定方式", row.auth.binding_mode === "inherit" ? "继承" : "覆盖"]);
    if (row.auth.binding) values.push(["认证绑定", row.auth.binding.name + " · " + row.auth.binding.target]);
    if (row.auth.mode === "provider" && row.auth.key_configured !== undefined) {
      values.push(["密钥", row.auth.key_configured ? "已配置" : "未配置"]);
    }
    if (row.auth.mode === "external") values.push(["凭据引用", row.auth.reference_configured ? "已配置" : "未配置"]);
  } else {
    values.push(["供应方", row.vendor ?? "未填写"], ["密钥", row.api_key_configured ? "已配置" : "未配置"]);
    if (row.default_binding) values.push(["默认绑定", row.default_binding.name + " · " + row.default_binding.target]);
  }
  return h("dl", { class: "connections-capabilities" },
    values.flatMap(([label, value]) => [h("dt", label), h("dd", String(value))]));
}

function referencesView(references: Reference[] | null) {
  const status = references === null ? "无法读取引用的 MCP 服务。" : "没有 MCP 服务引用此提供商。";
  return h("section", { class: "connections-capability-block", "aria-label": "引用的 MCP 服务" }, [
    h("h3", "引用的 MCP 服务"),
    references?.length ? h("ul", references.map(({ id, name }) => h("li", { key: id }, name))) : h("p", status),
  ]);
}

export default defineComponent({
  inheritAttrs: false,
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ObserverSettingsPageScope>, required: true },
    suspended: Boolean,
  },
  setup(props) {
    const api = configApi(props.host);
    const lifetime = new AbortController();
    const tab = ref<Tab>("mcp-server");
    const rows = ref<McpRow[]>([]);
    const providers = ref<McpProvider[]>([]);
    const providerStatus = ref("");
    const filter = ref("");
    const query = ref("");
    const refresh = ref(0);
    const loading = ref(false);
    const listError = ref("");
    const drawer = ref(false);
    const editor = ref<HTMLElement | null>(null);
    const record = ref<McpRow | null>(null);
    const original = ref<McpDraft | null>(null);
    const draft = ref<McpDraft | null>(null);
    const references = ref<Reference[] | null>(null);
    const preview = ref<McpServer | null>(null);
    const pending = ref(false);
    const error = ref("");
    const notice = ref("");
    const confirm = ref<"discard" | "delete" | null>(null);
    const conflicted = ref(false);
    const latest = ref<McpRow | null>(null);
    const dirty = computed(() => JSON.stringify(draft.value) !== JSON.stringify(original.value));
    const visible = computed(() => {
      const needle = query.value.trim().toLowerCase();
      return rows.value.filter((row) => row.name.toLowerCase().includes(needle) &&
        (!filter.value || ("transport" in row && row.transport === filter.value)));
    });
    let opener: HTMLElement | null = null;

    watch(dirty, (value) => props.scope.setDirty(value), { flush: "sync" });
    watch(pending, (value) => props.scope.setPending(value), { flush: "sync" });
    onBeforeUnmount(() => {
      lifetime.abort();
      props.scope.setDirty(false);
      props.scope.setPending(false);
    });

    watch([tab, refresh], async ([section], _, onCleanup) => {
      const request = new AbortController();
      const { signal } = request;
      onCleanup(() => request.abort());
      rows.value = [];
      loading.value = true;
      listError.value = "";
      try {
        await api.call("status", {}, signal);
        const items = await api.all<McpRow>(section + "-list", {}, signal);
        if (!signal.aborted) rows.value = items.sort((a, b) => a.name.localeCompare(b.name));
      } catch (failure) {
        if (!signal.aborted) listError.value = explain(failure);
      } finally {
        if (!signal.aborted) loading.value = false;
      }
    }, { immediate: true });

    watch(() => draft.value?.kind === "mcp-server" && draft.value.authMode === "provider",
      async (needsProviders, _, onCleanup) => {
        providers.value = [];
        providerStatus.value = "";
        if (!needsProviders) return;
        const request = new AbortController();
        const { signal } = request;
        onCleanup(() => request.abort());
        providerStatus.value = "正在读取 MCP 提供商…";
        try {
          const choices = await api.all<McpProvider>("mcp-provider-list", {}, signal);
          if (!signal.aborted) {
            providers.value = choices.sort((a, b) => a.name.localeCompare(b.name));
            providerStatus.value = "";
          }
        } catch (failure) {
          if (!signal.aborted) providerStatus.value = "无法读取 MCP 提供商。" + explain(failure);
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
          conflicted.value = true;
          latest.value = null;
          confirm.value = null;
          preview.value = null;
          notice.value = "";
        }
      } finally {
        if (!lifetime.signal.aborted) pending.value = false;
      }
    }

    function setDraft(row: McpRow | null) {
      const value = tab.value === "mcp-provider"
        ? providerDraft(row && "vendor" in row ? row : undefined)
        : serverDraft(row && "transport" in row ? row : undefined);
      record.value = row;
      original.value = { ...value };
      draft.value = value;
      conflicted.value = false;
      latest.value = null;
      preview.value = null;
    }

    async function readReferences(id: string, signal: AbortSignal) {
      references.value = null;
      const items = await api.all<Reference>("mcp-provider-references", { id }, signal);
      if (!signal.aborted) references.value = items.sort((a, b) => a.name.localeCompare(b.name));
    }

    function open(id?: string) {
      const section = tab.value;
      opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      drawer.value = true;
      notice.value = "";
      void nextTick(() => editor.value?.focus());
      void perform(async (signal) => {
        const row = id ? await api.call<McpRow>(section + "-get", { id }, signal) : null;
        if (signal.aborted) return;
        setDraft(row);
        if (id && section === "mcp-provider") await readReferences(id, signal);
      });
    }

    function close() {
      drawer.value = false;
      draft.value = original.value = null;
      record.value = latest.value = preview.value = null;
      confirm.value = null;
      references.value = null;
      conflicted.value = false;
      void nextTick(() => opener?.focus());
    }

    function requestClose() {
      if (pending.value) return;
      if (confirm.value) confirm.value = null;
      else if (dirty.value) confirm.value = "discard";
      else close();
    }

    function save(event: Event) {
      event.preventDefault();
      if (pending.value || conflicted.value || !draft.value) return;
      const previous = record.value;
      let config;
      try {
        if (draft.value.kind === "mcp-server" && draft.value.authMode === "provider" && !draft.value.providerId) {
          throw new Error("请选择 MCP 提供商。");
        }
        config = mcpChanges(draft.value, previous ? original.value : null);
      } catch (failure) {
        error.value = (failure as Error).message;
        return;
      }
      void perform(async (signal) => {
        const args: JsonObject = previous
          ? { id: previous.id, expected_revision: previous.revision, config } : { config };
        const action = tab.value + (previous ? "-update" : "-create");
        const saved = await api.call<McpRow>(action, args, signal);
        if (signal.aborted) return;
        setDraft(saved);
        notice.value = "已保存。";
        refresh.value++;
        if (tab.value === "mcp-provider") await readReferences(saved.id, signal);
      });
    }

    function loadLatest() {
      const row = record.value;
      if (!row) return;
      void perform(async (signal) => {
        const item = await api.call<McpRow>(tab.value + "-get", { id: row.id }, signal);
        if (!signal.aborted) latest.value = item;
      });
    }

    function useLatest() {
      const row = latest.value;
      if (!row) return;
      setDraft(row);
      error.value = "";
      refresh.value++;
      if ("vendor" in row) void perform((signal) => readReferences(row.id, signal));
    }

    function showPreview() {
      const row = record.value;
      if (!row) return;
      void perform(async (signal) => {
        const result = await api.call<McpServer>("mcp-server-resolve", { id: row.id }, signal);
        if (!signal.aborted) preview.value = result;
      });
    }

    function confirmDelete() {
      const row = record.value;
      if (!row) return;
      void perform(async (signal) => {
        if ("vendor" in row) await readReferences(row.id, signal);
        if (!signal.aborted) confirm.value = "delete";
      });
    }

    function remove() {
      const row = record.value;
      if (!row || ("vendor" in row && references.value?.length !== 0)) return;
      void perform(async (signal) => {
        await api.call(tab.value + "-delete", { id: row.id, expected_revision: row.revision }, signal);
        if (signal.aborted) return;
        close();
        notice.value = "已删除。";
        refresh.value++;
      });
    }

    function confirmation() {
      if (confirm.value === "discard") return h("section", { role: "alertdialog", "aria-label": "未保存的更改" }, [
        h("p", "关闭编辑将放弃未保存的更改。"),
        h("button", { type: "button", onClick: () => { confirm.value = null; } }, "继续编辑"),
        h("button", { type: "button", onClick: close }, "放弃更改"),
      ]);
      if (confirm.value !== "delete") return null;
      const linked = references.value ?? [];
      return h("section", { role: "alertdialog", "aria-label": "删除确认" }, [
        h("p", linked.length ? "以下 MCP 服务仍在使用此提供商：" + linked.map(({ name }) => name).join("、")
          : "删除「" + record.value?.name + "」？"),
        h("button", { type: "button", disabled: pending.value, onClick: () => { confirm.value = null; } }, "取消"),
        !linked.length && h("button", { type: "button", disabled: pending.value, onClick: remove }, "确认删除"),
      ]);
    }

    function table() {
      if (loading.value) return h("p", { role: "status" }, "正在读取配置…");
      if (listError.value) return h("p", { role: "alert" }, listError.value);
      if (!visible.value.length) return h("p", { class: "connections-note" }, "没有符合条件的记录。");
      const columns = tab.value === "mcp-server" ? ["名称", "传输方式", "认证方式"] : ["名称", "供应方", "密钥"];
      return h("div", { class: "connections-table-wrap" }, [h("table", {
        class: "connections-table", "aria-label": titles[tab.value],
      }, [
        h("thead", [h("tr", columns.map((label) => h("th", { scope: "col" }, label)))]),
        h("tbody", visible.value.map((row) => h("tr", { key: row.id }, [
          h("td", [h("button", { type: "button", onClick: () => open(row.id) }, row.name)]),
          ...("transport" in row ? [row.transport, authLabel(row.auth.mode)] : [row.vendor ?? "—",
            row.api_key_configured ? "已配置" : "未配置"]).map((value) => h("td", value)),
        ]))),
      ])]);
    }

    function renderDrawer() {
      const value = draft.value;
      const row = record.value;
      return h("div", { class: "connections-drawer" }, [
        h("button", { class: "connections-drawer-backdrop", type: "button", tabindex: -1,
          "aria-label": "关闭详情背景", onClick: requestClose }),
        h("section", { ref: editor, tabindex: -1, class: "connections-form",
          role: "dialog", "aria-label": titles[tab.value] + "详情",
          onKeydown: (event: KeyboardEvent) => {
            if (event.key !== "Escape") return;
            event.preventDefault();
            event.stopPropagation();
            requestClose();
          },
        }, [
          h("header", { class: "connections-form-head" }, [
            h("h2", row?.name ?? "新建 " + titles[tab.value]),
            h("button", { type: "button", disabled: pending.value, onClick: requestClose }, "关闭详情"),
          ]),
          error.value && h("p", { role: "alert" }, error.value),
          notice.value && h("p", { role: "status" }, notice.value),
          pending.value && h("p", { role: "status" }, "正在处理…"),
          value && h("form", { onSubmit: save }, [h("fieldset", {
            disabled: pending.value || confirm.value !== null || conflicted.value,
          }, [
            ...mcpFields(value, row, providers.value, providerStatus.value),
            h("div", { class: "connections-toolbar" }, [
              h("button", { type: "submit", disabled: !!row && !dirty.value }, "保存"),
              row && "transport" in row && h("button", { type: "button", disabled: dirty.value,
                onClick: showPreview }, "静态解析"),
              row && h("button", { type: "button", onClick: confirmDelete }, "删除"),
            ]),
          ])]),
          conflicted.value && h("section", { class: "connections-capability-block", "aria-label": "修订冲突" }, [
            h("button", { type: "button", disabled: pending.value, onClick: loadLatest }, "读取最新配置"),
            latest.value && resourceFacts(latest.value),
            latest.value && h("button", { type: "button", disabled: pending.value, onClick: useLatest },
              "放弃草稿并编辑最新配置"),
          ]),
          confirmation(),
          row && "vendor" in row && !pending.value && referencesView(references.value),
          preview.value && h("section", { "aria-label": "静态解析结果" }, [resourceFacts(preview.value)]),
        ]),
      ]);
    }

    return () => h("div", { class: "connections-view", inert: props.suspended }, [
      h("div", { class: "connections-body", inert: drawer.value }, [
        h("div", { class: "connections-nav", role: "tablist", "aria-label": "MCP 配置分类" },
          (Object.keys(titles) as Tab[]).map((section) => h("button", {
            key: section, type: "button", role: "tab", "aria-selected": tab.value === section,
            onClick: () => { tab.value = section; filter.value = query.value = notice.value = ""; },
          }, titles[section]))),
        h("p", { class: "connections-note" },
          "启用 Agentconf MCP 的发行版可使用 Streamable HTTP 服务。stdio、自定义传输和外部凭据仅支持保存和静态解析。修改连接或密钥后，请在能力管理中重新加载能力包。"),
        h("div", { class: "connections-toolbar" }, [
          h("button", { type: "button", disabled: loading.value || !!listError.value, onClick: () => open() },
            "新建 " + titles[tab.value]),
          h("button", { type: "button", disabled: loading.value, onClick: () => { refresh.value++; } }, "刷新"),
          input("搜索名称", query.value, (value) => { query.value = value; }, { type: "search" }),
          tab.value === "mcp-server" && select("传输筛选", filter.value, [["", "全部"],
            ...[...new Set(rows.value.flatMap((row) => "transport" in row ? [row.transport] : []))]
              .sort().map((transport) => [transport, transport] as const)],
          (value) => { filter.value = value; }),
        ]),
        !drawer.value && notice.value && h("p", { role: "status" }, notice.value),
        h("div", { class: "connections-workspace" }, [table()]),
      ]),
      drawer.value && renderDrawer(),
    ]);
  },
});
