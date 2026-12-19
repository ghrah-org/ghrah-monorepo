import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType, VNode } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import type { Arguments } from "./api.ts";
import TemplateEditor from "./template-editor.ts";
import { preview } from "./template-policy.ts";
import { templateStyles } from "./template-styles.ts";
import { fieldValue, notice, submit } from "./controls.ts";
import type { Template, TemplateCursor, TemplateMember, TemplateSummary } from "./template-client.ts";
import { allPages, identity, memberKey, packageName, templatesApi } from "./template-client.ts";

function kindLabel(member: TemplateMember) {
  if (member.type === "skill") return "技能";
  if (member.type === "mcp") return "MCP";
  return "工具";
}

export const AgentCreation = defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    busy: { type: Boolean, required: true },
    create: { type: Function as PropType<(value: Arguments) => Promise<void>>, required: true },
    cancel: { type: Function as PropType<() => void>, default: undefined },
  },
  setup(props) {
    const api = templatesApi(props.host);
    const lifetime = new AbortController();

    const templates = shallowRef<TemplateSummary[]>([]);
    const revisions = shallowRef<TemplateSummary[]>([]);
    const selected = ref("");
    const version = ref("");
    const snapshot = shallowRef<Template | null>(null);
    const editing = shallowRef<Template | null>(null);
    const savedRevision = ref<number | null>(null);
    async function editLatest(config: Template) {
      try {
        const latest = await api.get({ template_id: config.template_id }, lifetime.signal);
        if (!lifetime.signal.aborted && config === snapshot.value && !latest.archived_at) editing.value = latest;
      } catch {
        if (!lifetime.signal.aborted && config === snapshot.value) error.value = "无法读取可编辑的最新修订。";
      }
    }
    function saved(item: Template) {
      editing.value = null;
      if (item.template_id !== selected.value) return;
      revisions.value = [item, ...revisions.value.filter((row) => row.revision !== item.revision)
        .map((row) => ({ ...row, is_latest: false }))];
      savedRevision.value = item.revision;
    }
    const chosen = shallowRef(new Set<string>());
    const name = ref("");
    const description = ref("");
    const error = ref("");
    const loading = ref(true);

    onMounted(async () => {
      try {
        const records = await allPages<TemplateSummary, TemplateCursor>((cursor) =>
          api.list("", false, false, cursor, lifetime.signal));
        if (!lifetime.signal.aborted) templates.value = records;
      } catch {
        if (!lifetime.signal.aborted) error.value = "无法读取 Agent 模板。";
      } finally {
        loading.value = false;
      }
    });
    onUnmounted(() => { lifetime.abort(); });

    /** 创建页只消费模板修订保存的成员快照；目录可用性由服务端装配时权威校验。 */
    function memberGroups(members: TemplateMember[]) {
      const groups = new Map<string, TemplateMember[]>();
      for (const item of members) {
        const key = packageName(item) + "\u0000" + item.version;
        groups.set(key, [...(groups.get(key) ?? []), item]);
      }
      return [...groups.entries()];
    }
    function sectionHeading(step: string, title: string, detail: string): VNode {
      return h("header", { class: "agent-builder-section-head" }, [
        h("span", { class: "agent-builder-step", "aria-hidden": "true" }, step),
        h("div", { class: "agent-builder-section-title" }, [
          h("h4", title),
          h("p", detail),
        ]),
      ]);
    }
    function fieldLabel(text: string, control: VNode, className = ""): VNode {
      return h("label", { class: ["agent-builder-field", className] }, [h("span", text), control]);
    }

    watch(selected, async (template_id, _, cleanup) => {
      revisions.value = [];
      snapshot.value = null;
      version.value = "";
      if (!template_id) return;
      const request = new AbortController();
      cleanup(() => request.abort());
      error.value = "";
      try {
        const records = await api.revisions(template_id, request.signal);
        if (request.signal.aborted) return;
        revisions.value = records;
        version.value = String(records.find((item) => item.is_latest)?.revision ?? "");
      } catch {
        if (!request.signal.aborted) error.value = "无法读取模板修订。";
      }
    }, { flush: "sync" });
    watch(version, async (revision, _, cleanup) => {
      snapshot.value = null;
      savedRevision.value = null;
      chosen.value = new Set();
      if (!revision) return;
      const templateId = selected.value;
      error.value = "";
      const request = new AbortController();
      cleanup(() => request.abort());
      try {
        const record = await api.get({ template_id: templateId, revision: Number(revision) }, request.signal);
        if (request.signal.aborted || selected.value !== templateId || version.value !== revision) return;
        if (record.template_id !== templateId || String(record.revision) !== revision) {
          error.value = "读取的模板修订不匹配，请重新选择。";
          return;
        }
        if (record.archived_at) {
          error.value = "模板已归档，请重新选择。";
          return;
        }
        const members = record.available_members;
        name.value = record.title || record.name;
        description.value = record.description;
        chosen.value = new Set(members.map(memberKey));
        snapshot.value = record;
      } catch {
        if (!request.signal.aborted) error.value = "无法读取指定模板修订。";
      }
    }, { flush: "sync" });

    return () => {
      const config = snapshot.value;
      const policy = config && preview(config);
      const members = config?.available_members ?? [];
      const groups = memberGroups(members);
      const selectedTotal = members.filter((item) => chosen.value.has(memberKey(item))).length;
      return h("div", { class: "project-agent-create" }, [
        h("header", { class: "agent-builder-hero" }, [
          h("div", { class: "agent-builder-hero-copy" }, [
            h("span", { class: "agent-builder-eyebrow" }, "NEW INSTANCE"),
            h("h4", "创建 Agent 实例"),
            h("p", "从模板修订生成一份可独立运行的配置。保留需要的能力成员，普通工具的默认别名由 Core 分配。"),
          ]),
          h("div", { class: "agent-builder-hero-badges", "aria-label": "实例特性" }, [
            h("span", "模板驱动"),
            h("span", "版本快照"),
          ]),
        ]),
        notice(error.value),
        h("section", { class: "agent-builder-card agent-builder-source" }, [
          sectionHeading("01", "来源模板", "选择模板及其修订，成员清单将按该修订完整载入。"),
          h("div", { class: "agent-builder-source-grid" }, [
            fieldLabel("Agent 模板", h("select", {
              value: selected.value, disabled: loading.value || props.busy,
              onChange: (event: Event) => { selected.value = (event.target as HTMLSelectElement).value; },
            }, [
              h("option", { value: "" }, loading.value ? "正在读取模板" : "选择模板"),
              ...templates.value.map((item) => h("option", { value: item.template_id }, item.title || identity(item))),
            ])),
            fieldLabel("模板修订", h("select", {
              value: version.value, disabled: !revisions.value.length || props.busy,
              onChange: (event: Event) => { version.value = (event.target as HTMLSelectElement).value; },
            }, revisions.value.map((item) => h("option", { value: String(item.revision) }, "v" + item.revision)))),
          ]),
        ]),
        config && policy && h("section", { class: "agent-builder-card", "aria-label": "修订配置" }, [
          h("strong", "v" + config.revision + " · " + (config.endpoint_name ?? "未指定端点")),
          h("p", policy.options.join(" · ") || "模型参数沿用端点默认值"),
          h("p", "创建时应用系统提示词、迭代上限和通信超时。模型参数还需符合运行端点的限制。"),
          h("p", "Top K 仅适用于 Messages。Messages 的温度最大为 1，且不能同时设置温度和 Top P。"),
          h("p", "审批申请和 " + policy.requested + " 条正向路径申请仅作记录，不会授予权限。"),
          policy.issues.length > 0 && h("div", { role: "alert" }, [
            h("p", "此修订不能用于新建。请先修订 " + policy.issues.join("、") + "。"),
            h("button", { type: "button", disabled: props.busy, onClick: () => editLatest(config) },
              "编辑模板最新修订"),
          ]),
          savedRevision.value && h("button", { type: "button", disabled: props.busy, onClick: () => {
            version.value = String(savedRevision.value);
          } }, "切换到已保存的 v" + savedRevision.value),
        ]),
        editing.value && h("div", { class: "templates" }, [
          h("style", templateStyles),
          h(TemplateEditor, { host: props.host, template: editing.value,
            onClose: () => { editing.value = null; }, onSaved: saved }),
        ]),
        config && h("form", {
          class: "agent-builder-form", key: config.template_id + ":" + config.revision,
          onSubmit: (event: Event) => submit(event, async (data) => {
            if (props.busy || config !== snapshot.value) return;
            await props.create({
              template_id: config.template_id, template_revision: config.revision,
              name: fieldValue(data, "name"), description: fieldValue(data, "description"),
              abilities: config.available_members
                .filter((item) => chosen.value.has(memberKey(item))),
            });
          }),
        }, [
          h("section", { class: "agent-builder-card" }, [
            sectionHeading("02", "实例信息", "为这份配置起个名称，并说明它负责的工作。"),
            h("div", { class: "agent-builder-info-grid" }, [
              fieldLabel("Agent 名称", h("input", {
                name: "name", required: true, value: name.value, disabled: props.busy,
                placeholder: "例如：代码审阅助手",
                onInput: (event: Event) => { name.value = (event.currentTarget as HTMLInputElement).value; },
              })),
              fieldLabel("Agent 说明", h("input", {
                name: "description", value: description.value, disabled: props.busy,
                placeholder: "可选，简述用途或工作范围",
                onInput: (event: Event) => { description.value = (event.currentTarget as HTMLInputElement).value; },
              })),
            ]),
          ]),
          h("section", { class: "agent-builder-card agent-builder-members" }, [
            sectionHeading("03", "可用成员", "模板修订保存的成员快照。全部成员保持可见；取消选择后不授予、不绑定，普通工具的默认绑定由 Core 决定。"),
            h("div", { class: "agent-builder-metrics", "aria-live": "polite" }, [
              h("span", { class: "agent-builder-metric is-accent" }, [
                h("strong", String(selectedTotal)),
                " / " + members.length + " 已选成员",
              ]),
              h("span", { class: "agent-builder-metric" }, groups.length + " 个能力包"),
            ]),
            !members.length && h("div", { class: "agent-builder-empty" }, "此修订未配置可用成员。"),
            !!groups.length && h("div", { class: "agent-builder-package-list" }, groups.map(([group, groupMembers]) => {
              const [pkg, memberVersion] = group.split("\u0000");
              const first = groupMembers[0];
              if (!first) return null;
              const selectedInGroup = groupMembers.filter((item) => chosen.value.has(memberKey(item))).length;
              const kernel = first.ability_type === "kernel";
              return h("section", { key: group, class: "template-snapshot-group agent-builder-package" }, [
                h("header", { class: "agent-builder-package-head" }, [
                  h("div", { class: "agent-builder-package-title" }, [
                    h("span", {
                      class: ["agent-builder-package-mark", kernel ? "is-kernel" : "is-external"],
                      "aria-hidden": "true",
                    }, kernel ? "K" : "E"),
                    h("div", { class: "agent-builder-package-identity" }, [
                      h("h5", pkg),
                      h("div", { class: "agent-builder-package-meta" }, [
                        h("span", { class: ["agent-builder-chip", kernel ? "is-kernel" : "is-external"] }, kernel ? "内核包" : "外部包"),
                        h("span", { class: "agent-builder-chip is-version" }, "v" + memberVersion),
                        h("span", { class: "agent-builder-package-count" }, selectedInGroup + " / " + groupMembers.length + " 已选"),
                      ]),
                    ]),
                  ]),
                ]),
                h("div", { class: "agent-builder-member-list" }, groupMembers.map((item) => {
                  const key = memberKey(item);
                  const active = chosen.value.has(key);
                  return h("div", {
                    key, class: ["template-snapshot-member", "agent-builder-member", { "is-selected": active }],
                  }, [
                    h("label", { class: "agent-builder-member-main" }, [
                      h("input", {
                        type: "checkbox", checked: active, disabled: props.busy,
                        onChange: (event: Event) => {
                          const next = new Set(chosen.value);
                          if ((event.target as HTMLInputElement).checked) next.add(key);
                          else next.delete(key);
                          chosen.value = next;
                        },
                      }),
                      h("span", { class: "agent-builder-member-copy" }, [
                        h("span", { class: "agent-builder-member-name" }, item.member),
                        h("span", { class: "agent-builder-member-meta" }, [
                          h("span", { class: ["agent-builder-kind", "is-" + item.type] }, kindLabel(item)),
                          h("span", null, "v" + item.version),
                        ]),
                      ]),
                    ]),
                  ]);
                })),
              ]);
            })),
          ]),
          h("footer", { class: "agent-builder-footer" }, [
            h("p", { class: "agent-builder-footnote" }, "保存后，模板中的全部成员可见，仅授予已选成员的指定版本；后续可在实例的可用能力中调整。"),
            h("div", { class: "agent-builder-actions" }, [
              props.cancel && h("button", {
                type: "button", class: "agent-builder-cancel", disabled: props.busy, onClick: props.cancel,
              }, "取消"),
              h("button", { type: "submit", class: "agent-builder-submit", disabled: props.busy }, "创建 Agent"),
            ]),
          ]),
        ]),
      ]);
    };
  },
});
