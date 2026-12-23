import type { ObserverHost, ObserverSettingsPageScope } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from "vue";
import type { Template, TemplateCursor, TemplateSummary } from "./template-client.ts";
import { errorMessage, identity, memberKey, templatesApi } from "./template-client.ts";
import TemplateEditor from "./template-editor.ts";
import { archiveTemplate } from "./template-receipts.ts";
import { templateStyles } from "./template-styles.ts";

function key(ref: TemplateCursor) {
  return ref.template_id + ":" + ref.revision;
}

export default defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ObserverSettingsPageScope>, required: true },
  },
  setup(props) {
    const api = templatesApi(props.host);
    const rows = shallowRef<TemplateSummary[]>([]);
    const cursor = shallowRef<TemplateCursor | null>(null);
    const selected = shallowRef<Template | null>(null);
    const history = shallowRef<TemplateSummary[]>([]);
    const editing = shallowRef<{ template: Template | null } | null>(null);
    const archiveTarget = shallowRef<TemplateSummary | null>(null);
    const archiveCancel = ref<HTMLButtonElement | null>(null);
    const createButton = ref<HTMLButtonElement | null>(null);
    const query = ref("");
    const includeArchived = ref(false);
    const includeHistory = ref(false);
    const loading = ref(false);
    const writing = ref(false);
    const failure = ref("");
    const notice = ref("");
    const life = new AbortController();
    let listRequest: AbortController | undefined;
    let detailRequest: AbortController | undefined;
    let editOrigin: HTMLElement | null = null;
    let archiveOrigin: HTMLElement | null = null;

    watch(writing, (pending) => props.scope.setPending(pending), { flush: "sync" });
    onBeforeUnmount(() => {
      listRequest?.abort();
      detailRequest?.abort();
      life.abort();
      props.scope.setPending(false);
    });
    onMounted(() => { void read(); });
    watch([query, includeArchived, includeHistory], () => { void read(); });

    async function read(append = false) {
      if (append && (loading.value || !cursor.value)) return;
      const previous = append ? cursor.value : null;
      listRequest?.abort();
      const request = new AbortController();
      listRequest = request;
      loading.value = true;
      failure.value = "";
      try {
        const page = await api.list(query.value.trim(), includeArchived.value, includeHistory.value, previous, request.signal);
        if (request.signal.aborted) return;
        rows.value = append ? [...rows.value, ...page.items] : page.items;
        cursor.value = page.next;
      } catch (error) {
        if (!request.signal.aborted) failure.value = errorMessage(error, "无法读取模板列表。");
      } finally {
        if (!request.signal.aborted) loading.value = false;
      }
    }

    async function select(ref: TemplateCursor, edit = false) {
      detailRequest?.abort();
      const request = new AbortController();
      detailRequest = request;
      failure.value = "";
      try {
        const result = await api.get({ template_id: ref.template_id, revision: ref.revision }, request.signal);
        if (request.signal.aborted) return;
        selected.value = result;
        if (edit) {
          if (!result.is_latest || result.archived_at) {
            failure.value = "只能编辑最新且未归档的修订。";
          } else {
            editing.value = { template: result };
          }
        } else {
          history.value = [];
          const revisions = await api.revisions(ref.template_id, request.signal);
          if (!request.signal.aborted) history.value = revisions;
        }
      } catch (error) {
        if (!request.signal.aborted) failure.value = errorMessage(error, "无法读取模板详情。");
      }
    }

    function closeEditor() {
      editing.value = null;
      const previous = editOrigin;
      void nextTick(() => {
        if (previous?.isConnected) previous.focus();
        else createButton.value?.focus();
      });
    }

    function saved(template: Template) {
      closeEditor();
      notice.value = "已保存模板 " + identity(template) + " v" + template.revision;
      void read();
      void select(template);
    }

    function openArchive(row: TemplateSummary) {
      detailRequest?.abort();
      notice.value = "";
      archiveOrigin = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      archiveTarget.value = row;
      void nextTick(() => archiveCancel.value?.focus());
    }

    function cancelArchive() {
      if (writing.value) return;
      archiveTarget.value = null;
      const previous = archiveOrigin;
      void nextTick(() => previous?.focus());
    }

    async function archive() {
      const row = archiveTarget.value;
      if (!row || writing.value) return;
      failure.value = "";
      writing.value = true;
      try {
        await archiveTemplate(api, row, life.signal);
        if (life.signal.aborted) return;
        archiveTarget.value = null;
        notice.value = "已归档 " + identity(row);
        if (selected.value?.template_id === row.template_id) {
          if (includeArchived.value) void select(selected.value);
          else selected.value = null;
        }
        void read();
        void nextTick(() => createButton.value?.focus());
      } catch (error) {
        if (!life.signal.aborted) {
          archiveTarget.value = null;
          failure.value = errorMessage(error, "归档结果尚未确认，请刷新并查看已归档模板。");
          void nextTick(() => archiveOrigin?.focus());
        }
      } finally {
        if (!life.signal.aborted) writing.value = false;
      }
    }

    function checkbox(label: string, state: typeof includeArchived) {
      return h("label", { class: "templates-check" }, [
        h("input", {
          type: "checkbox", checked: state.value,
          onChange: (event: Event) => {
            if (event.currentTarget instanceof HTMLInputElement) state.value = event.currentTarget.checked;
          },
        }), label,
      ]);
    }

    function card(item: TemplateSummary) {
      const name = identity(item);
      const mayEdit = item.is_latest && !item.archived_at;
      const badge = (label: string, accent = false) =>
        h("span", { class: ["template-card-badge", { "is-accent": accent }] }, label);
      return h("li", { key: key(item) }, [h("article", {
        class: ["template-card", {
          "is-selected": selected.value && key(selected.value) === key(item), "is-archived": item.archived_at,
        }],
        onClick: (event: MouseEvent) => {
          if (event.target instanceof Element && !event.target.closest("button")) void select(item);
        },
      }, [
        h("header", { class: "template-card-head" }, [
          h("div", { class: "template-card-titles" }, [
            h("h3", [h("button", {
              type: "button", class: "template-card-open", "aria-label": "查看 " + name + " v" + item.revision,
              onClick: () => select(item),
            }, item.title || name)]),
            item.title && item.title !== name && h("p", { class: "template-card-identity" }, name),
          ]),
          h("span", { class: "template-card-version" }, "v" + item.revision),
        ]),
        h("div", { class: "template-card-badges" }, [
          item.is_latest && badge("最新", true), item.deprecated && badge("已弃用"), item.archived_at && badge("已归档"),
          ...item.tags.map((tag) => badge(tag)),
        ]),
        h("p", { class: "template-card-meta" }, "更新时间 " + item.created_at.slice(0, 10)),
        mayEdit && h("footer", { class: "template-card-actions" }, [
          h("button", {
            type: "button", onClick: (event: MouseEvent) => {
              editOrigin = event.currentTarget instanceof HTMLElement ? event.currentTarget : null;
              void select(item, true);
            },
          }, "编辑"),
          h("button", { type: "button", onClick: () => openArchive(item) }, "归档"),
        ]),
      ])]);
    }

    function detail(item: Template) {
      return h("section", { class: "templates-detail", "aria-label": "模板详情" }, [
        h("header", { class: "templates-detail-head" }, [
          h("div", [
            h("h3", item.title || identity(item)),
            h("p", { class: "templates-detail-sub" }, identity(item) + " · v" + item.revision),
          ]),
        ]),
        item.description && h("p", item.description),
        h("dl", { class: "templates-facts" }, [
          h("div", { class: "templates-fact" }, [h("dt", "模型端点"), h("dd", item.endpoint_name || "未配置")]),
          h("div", { class: "templates-fact" }, [h("dt", "轮次上限"), h("dd", String(item.max_iterations))]),
          h("div", { class: "templates-fact" }, [h("dt", "通信超时"), h("dd", String(item.communication_timeout) + " 秒")]),
        ]),
        h("h4", "可用成员"),
        item.available_members.length ? h("ul", item.available_members.map((member) =>
          h("li", { key: memberKey(member) }, member.member + " · " + (member.version ?? "内核") + " · " +
            (member.type === "skill" ? "技能" : member.type === "mcp" ? "MCP" : "工具")))) : h("p", "未配置成员。"),
        h("h4", "系统提示词"),
        h("pre", { class: "templates-prompt" }, item.system_prompt || "—"),
        h("h4", "历史修订"),
        h("div", { class: "templates-actions" }, history.value.map((revision) => h("button", {
          key: key(revision), type: "button", "aria-pressed": key(item) === key(revision),
          onClick: () => select(revision),
        }, "v" + revision.revision))),
      ]);
    }

    return () => h("section", { class: "templates", "aria-label": "Agent 模板管理" }, [
      h("style", templateStyles),
      h("div", { class: "templates-list", inert: editing.value !== null || archiveTarget.value !== null }, [
        h("header", { class: "templates-head" }, [
          h("div", { class: "templates-heading" }, [
            h("h2", "Agent 模板"),
            h("p", { class: "templates-hint" }, "模板存在当前实例，用于在创建 Agent 时一次性填充配置。"),
          ]),
          h("div", { class: "templates-actions" }, [
            h("button", { type: "button", disabled: loading.value, onClick: () => read() }, "刷新"),
            h("button", {
              ref: createButton, type: "button", class: "template-primary",
              onClick: () => {
                detailRequest?.abort();
                editOrigin = createButton.value;
                editing.value = { template: null };
              },
            }, "新建模板"),
          ]),
        ]),
        h("div", { class: "templates-toolbar" }, [
          h("input", {
            type: "search", class: "templates-search", value: query.value,
            placeholder: "按名称或标签搜索模板", "aria-label": "搜索模板",
            onInput: (event: Event) => {
              if (event.currentTarget instanceof HTMLInputElement) query.value = event.currentTarget.value;
            },
          }),
          checkbox("显示已归档", includeArchived), checkbox("显示全部版本", includeHistory),
        ]),
        failure.value && h("p", { class: "templates-alert", role: "alert" }, failure.value),
        notice.value && h("p", { class: "templates-notice", role: "status" }, notice.value),
        loading.value && h("p", { class: "templates-state", role: "status" }, "正在读取模板…"),
        !loading.value && !rows.value.length && h("p", { class: "templates-state" },
          query.value ? "没有匹配的模板。" : "暂无 Agent 模板。"),
        h("ul", { class: "templates-grid" }, rows.value.map(card)),
        cursor.value && h("button", { type: "button", disabled: loading.value, onClick: () => read(true) }, "加载更多模板"),
        selected.value && detail(selected.value),
      ]),
      editing.value ? h(TemplateEditor, {
        host: props.host, scope: props.scope, template: editing.value.template,
        onClose: closeEditor, onSaved: saved,
      }) : null,
      archiveTarget.value && h("div", { class: "template-confirm" }, [
        h("section", {
          role: "alertdialog", "aria-label": "归档模板", "aria-modal": "true",
          onKeydown: (event: KeyboardEvent) => {
            if (event.key === "Escape") {
              event.preventDefault();
              event.stopPropagation();
              cancelArchive();
            }
          },
        }, [
          h("h2", "归档模板"),
          h("p", "归档 " + identity(archiveTarget.value) + "，保留其全部修订。"),
          h("div", [
            h("button", { ref: archiveCancel, type: "button", disabled: writing.value, onClick: cancelArchive }, "取消"),
            h("button", { type: "button", disabled: writing.value, onClick: archive }, "确认归档"),
          ]),
        ]),
      ]),
    ]);
  },
});
