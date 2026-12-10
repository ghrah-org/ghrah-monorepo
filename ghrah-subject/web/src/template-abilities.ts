import type { PropType } from "vue";
import { defineComponent, h, ref } from "vue";
import type { AbilityChoice, AbilityRef, AbilityRequirement } from "./template-client.ts";
import { memberKey } from "./template-client.ts";

const kinds = { operation: "Operation", skill: "Skill" };
const requirements: Record<AbilityRequirement, string> = {
  conversation_model: "需要支持纯文本回复的模型",
};

function requirementLabel(choice: AbilityChoice | undefined) {
  if (choice?.requirement) {
    return h("span", { class: "template-card-badge" }, requirements[choice.requirement]);
  }
}

export default defineComponent({
  props: {
    choices: { type: Array as PropType<AbilityChoice[]>, required: true },
    selected: { type: Array as PropType<AbilityRef[]>, required: true },
    loading: Boolean,
    failure: String,
    retry: { type: Function as PropType<() => void>, required: true },
    defaultBinding: { type: Function as PropType<(ref: AbilityRef, name: string | null) => void>, required: true },
    choose: { type: Function as PropType<(choice: AbilityRef, checked: boolean) => void>, required: true },
  },
  setup(props) {
    const search = ref("");
    return () => {
      const selected = new Set(props.selected.map(memberKey));
      const current = new Map(props.choices.map((choice) => [memberKey(choice), choice]));
      const needle = search.value.trim().toLowerCase();
      const groups = new Map<string, AbilityChoice[]>();
      for (const choice of props.choices) {
        const key = choice.package + " · " + choice.version;
        if (!(key + " " + choice.member + " " + choice.description).toLowerCase().includes(needle)) continue;
        const group = groups.get(key) ?? [];
        group.push(choice);
        groups.set(key, group);
      }
      return h("fieldset", { class: "template-form-group" }, [
        h("legend", "能力"),
        h("p", { class: "template-form-hint" }, "按包和版本选择 Agent 可使用的成员。"),
        props.failure && h("p", { class: "templates-alert", role: "alert" }, props.failure),
        props.loading && h("p", { role: "status" }, "正在读取能力目录…"),
        h("div", { class: "template-choice-tools" }, [
          h("input", {
            type: "search", value: search.value, placeholder: "搜索能力包或成员", "aria-label": "搜索能力包或成员",
            onInput: (event: Event) => {
              if (event.currentTarget instanceof HTMLInputElement) search.value = event.currentTarget.value;
            },
          }),
          h("button", { type: "button", disabled: props.loading, onClick: props.retry }, "刷新能力候选"),
        ]),
        props.selected.length > 0 && h("ul", { class: "template-selected", "aria-label": "已选成员" },
          props.selected.map((ref) => h("li", { key: memberKey(ref) }, [
            h("span", ref.package + " · " + ref.version + " · " + ref.member),
            requirementLabel(current.get(memberKey(ref))),
            ((current.get(memberKey(ref))?.declarable && current.get(memberKey(ref))?.bindable)
              || ref.default_binding != null) &&
              h("label", [
                h("input", {
                  type: "checkbox", checked: ref.default_binding != null,
                  onChange: (event: Event) => {
                    props.defaultBinding(ref, (event.currentTarget as HTMLInputElement).checked ? ref.member : null);
                  },
                }),
                "默认绑定 " + ref.member,
              ]),
            ref.default_binding != null && h("label", [
              "默认工具名 " + ref.member,
              h("input", {
                value: ref.default_binding, required: true, pattern: "[A-Za-z0-9_\\-]{1,64}",
                onInput: (event: Event) =>
                  props.defaultBinding(ref, (event.currentTarget as HTMLInputElement).value),
              }),
            ]),
            !props.loading && !props.failure && !current.has(memberKey(ref)) && h("span", { class: "template-card-badge" }, "不可用"),
            h("button", {
              type: "button", "aria-label": "移除 " + ref.member, onClick: () => props.choose(ref, false),
            }, "移除"),
          ]))),
        !props.loading && !props.failure && groups.size === 0 && h("p", { class: "template-form-hint" },
          props.choices.length ? "没有匹配的能力。" : "暂无可选择的能力。"),
        h("div", { class: "template-choice-list" }, [...groups].map(([key, items]) =>
          h("details", { key }, [
            h("summary", key),
            ...items.map((item) => h("label", { class: "template-form-check", key: memberKey(item) }, [
              h("input", {
                type: "checkbox", checked: selected.has(memberKey(item)),
                onChange: (event: Event) => {
                  if (event.currentTarget instanceof HTMLInputElement) props.choose(item, event.currentTarget.checked);
                },
              }),
              h("span", { title: item.description }, item.member),
              h("span", { class: "template-card-badge" }, kinds[item.kind]),
              requirementLabel(item),
            ])),
          ]))),
      ]);
    };
  },
});
