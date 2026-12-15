import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import type { Arguments } from "./api.ts";
import { fieldValue, notice, submit } from "./controls.ts";
import type { Template, TemplateCursor, TemplateMember, TemplateSummary } from "./template-client.ts";
import { choiceMember, identity, memberKey, templatesApi } from "./template-client.ts";

function toolName(member: TemplateMember) {
  return member.member.split(".").slice(2).join(".");
}

export const AgentCreation = defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    busy: { type: Boolean, required: true },
    create: { type: Function as PropType<(value: Arguments) => Promise<void>>, required: true },
  },
  setup(props) {
    const api = templatesApi(props.host);
    const lifetime = new AbortController();
    let selection: AbortController | undefined;
    const templates = shallowRef<TemplateSummary[]>([]);
    const revisions = shallowRef<TemplateSummary[]>([]);
    const selected = ref("");
    const version = ref("");
    const snapshot = shallowRef<Template | null>(null);
    const available = shallowRef<Set<string> | null>(null);
    const chosen = shallowRef(new Set<string>());
    const aliases = shallowRef(new Map<string, string>());
    const name = ref("");
    const description = ref("");
    const error = ref("");
    const loading = ref(true);

    onMounted(async () => {
      try {
        const records = [];
        let cursor: TemplateCursor | null = null;
        do {
          const page = await api.list("", false, false, cursor, lifetime.signal);
          records.push(...page.items);
          cursor = page.next;
        } while (cursor !== null);
        templates.value = records;
      } catch {
        if (!lifetime.signal.aborted) error.value = "无法读取 Agent 模板。";
      } finally {
        loading.value = false;
      }
      try {
        const result = await api.choices(lifetime.signal);
        const members = result.flatMap((choice) => {
          const member = choiceMember(choice);
          return member ? [memberKey(member)] : [];
        });
        if (!lifetime.signal.aborted) available.value = new Set(members);
      } catch {
        // 目录读取失败时保留原行为：由创建请求返回权威校验结果。
      }
    });
    onUnmounted(() => { lifetime.abort(); selection?.abort(); });

    function stale(item: TemplateMember) {
      return item.ability_type === "external" && available.value !== null && !available.value.has(memberKey(item));
    }
    function defaultAliases(members: TemplateMember[]) {
      return new Map<string, string>(members.flatMap((item) =>
        item.type !== "skill" && (item.type === "operation" || item.type === "mcp")
          ? [[memberKey(item), toolName(item)]] : [],
      ));
    }

    watch(selected, async (template_id) => {
      selection?.abort();
      revisions.value = [];
      snapshot.value = null;
      version.value = "";
      if (!template_id) return;
      const request = new AbortController();
      selection = request;
      error.value = "";
      try {
        const records = await api.revisions(template_id, request.signal);
        if (request.signal.aborted) return;
        revisions.value = records;
        version.value = String(records.find((item) => item.is_latest)?.revision ?? "");
      } catch {
        if (!request.signal.aborted) error.value = "无法读取模板修订。";
      }
    });
    watch(version, async (revision) => {
      snapshot.value = null;
      chosen.value = new Set();
      aliases.value = new Map();
      if (!revision) return;
      selection?.abort();
      const request = new AbortController();
      selection = request;
      try {
        const record = await api.get({ template_id: selected.value, revision: Number(revision) }, request.signal);
        if (!request.signal.aborted) {
          const members = record.available_members;
          name.value = record.title || record.name;
          description.value = record.description;
          chosen.value = new Set(members.filter((item) => !stale(item)).map(memberKey));
          aliases.value = defaultAliases(members);
          snapshot.value = record;
        }
      } catch {
        if (!request.signal.aborted) error.value = "无法读取指定模板修订。";
      }
    });

    return () => {
      const config = snapshot.value;
      const missing = config ? config.available_members.filter(stale) : [];
      return h("div", { class: "project-agent-create" }, [
        notice(error.value),
        h("label", ["Agent 模板", h("select", {
          value: selected.value, disabled: loading.value || props.busy,
          onChange: (event: Event) => { selected.value = (event.target as HTMLSelectElement).value; },
        }, [
          h("option", { value: "" }, loading.value ? "正在读取模板" : "选择模板"),
          ...templates.value.map((item) => h("option", { value: item.template_id }, item.title || identity(item))),
        ])]),
        h("label", ["模板修订", h("select", {
          value: version.value, disabled: !revisions.value.length || props.busy,
          onChange: (event: Event) => { version.value = (event.target as HTMLSelectElement).value; },
        }, revisions.value.map((item) => h("option", { value: String(item.revision) }, "v" + item.revision)))]),
        config && h("form", { key: config.template_id + ":" + config.revision,
          onSubmit: (event: Event) => submit(event, (data) => props.create({
            template_id: config.template_id, template_revision: config.revision,
            name: fieldValue(data, "name"), description: fieldValue(data, "description"),
            abilities: config.available_members
              .filter((item) => chosen.value.has(memberKey(item)) && !stale(item))
              .map((item) => {
                const alias = aliases.value.get(memberKey(item));
                return alias === undefined ? item : { ...item, default_binding: alias };
              }),
          })),
        }, [
          missing.length > 0 && notice(
            "模板修订引用了当前目录中已不存在的成员，创建时会跳过：" +
              missing.map((item) => `${item.member}（${item.version ?? "内核"}）`).join("、"),
          ),
          h("label", ["Agent 名称", h("input", {
            name: "name", required: true, value: name.value,
            onInput: (event: Event) => { name.value = (event.currentTarget as HTMLInputElement).value; },
          })]),
          h("label", ["Agent 说明", h("input", {
            name: "description", value: description.value,
            onInput: (event: Event) => { description.value = (event.currentTarget as HTMLInputElement).value; },
          })]),
          h("fieldset", { disabled: props.busy }, [
            h("legend", "可用成员"),
            !!config.available_members.length && h("p", "已选用模板的成员，可按需减少成员或调整工具名。"),
            !config.available_members.length && h("span", "此修订未配置可用成员。"),
            ...config.available_members.map((item) => {
              const key = memberKey(item);
              const alias = aliases.value.get(key);
              return h("div", { key }, [h("label", [
                h("input", {
                  type: "checkbox", checked: chosen.value.has(key) && !stale(item),
                  disabled: stale(item) || props.busy,
                  onChange: (event: Event) => {
                    const next = new Set(chosen.value);
                    if ((event.target as HTMLInputElement).checked) next.add(key);
                    else next.delete(key);
                    chosen.value = next;
                  },
                }),
                `${item.member} (${item.version ?? "内核"})` + (item.type === "skill" ? " · 技能" : "") +
                  (stale(item) ? " · 当前目录不可用" : ""),
              ]),
              chosen.value.has(key) && alias !== undefined && !stale(item) && h("label", [
                "默认工具名 " + toolName(item),
                h("input", {
                  value: alias, required: true, pattern: "[A-Za-z0-9_\\-]{1,64}",
                  onInput: (event: Event) => {
                    aliases.value = new Map(aliases.value).set(key, (event.currentTarget as HTMLInputElement).value);
                  },
                }),
              ])]);
            }),
          ]),
          h("button", { type: "submit", disabled: props.busy }, "创建 Agent"),
        ]),
      ]);
    };
  },
});
