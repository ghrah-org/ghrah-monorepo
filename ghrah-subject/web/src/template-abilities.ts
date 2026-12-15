import type { PropType } from "vue";
import { computed, defineComponent, h } from "vue";
import type { AbilityChoice, TemplateMember } from "./template-client.ts";
import { choiceMember, memberKey } from "./template-client.ts";

/** 模板编辑器的可用成员选择器；每个成员按完整名、版本和来源区分。 */
export default defineComponent({
  props: {
    choices: { type: Array as PropType<AbilityChoice[]>, required: true },
    selected: { type: Array as PropType<TemplateMember[]>, required: true },
    loading: { type: Boolean, required: true },
    failure: { type: String, required: true },
    retry: { type: Function as PropType<() => void>, required: true },
    choose: { type: Function as PropType<(choice: AbilityChoice | null, checked: boolean, target: TemplateMember) => void>, required: true },
    onValid: { type: Function as PropType<(valid: boolean) => void>, required: false },
  },
  setup(props) {
    const choices = computed(() => props.choices.flatMap((choice) => {
      const member = choiceMember(choice);
      return member ? [{ choice, member }] : [];
    }));
    const known = computed(() => new Set(choices.value.map((entry) => memberKey(entry.member))));
    const selectedKeys = computed(() => new Set(props.selected.map(memberKey)));
    const extra = computed(() => props.selected.filter((item) => !known.value.has(memberKey(item))));
    const groups = computed(() => [
      { kind: "operation" as const, title: "工具成员", rows: choices.value.filter((entry) => entry.choice.kind === "operation") },
      { kind: "skill" as const, title: "技能成员", rows: choices.value.filter((entry) => entry.choice.kind === "skill") },
    ]);
    return () => h("fieldset", { class: "template-form-group" }, [
      h("legend", "可用成员"),
      h("small", "从能力目录选择此模板允许使用的成员。同一成员只能选一个版本，勾选其他版本会替换当前选择。"),
      props.failure && h("p", { class: "template-form-hint", role: "status" }, [
        props.failure + " ",
        h("button", { type: "button", onClick: props.retry }, "重试"),
      ]),
      props.loading && h("p", { class: "template-form-hint", role: "status" }, "正在读取成员目录…"),
      ...groups.value.filter((group) => group.rows.length > 0).map((group) => h("div", { key: group.kind, class: "template-ability-group" }, [
        h("h4", group.title),
        ...group.rows.map(({ choice, member }) => {
          const key = memberKey(member);
          const version = member.version ?? "内核";
          return h("label", { class: "template-form-check", key, title: choice.description }, [
            h("input", {
              type: "checkbox", checked: selectedKeys.value.has(key),
              onChange: (event: Event) => {
                if (event.currentTarget instanceof HTMLInputElement) props.choose(choice, event.currentTarget.checked, member);
              },
            }),
            h("span", member.member),
            h("span", { class: "template-card-badge" }, version),
            h("span", { class: "template-card-badge" }, group.kind === "skill" ? "技能" : "工具"),
          ]);
        }),
      ])),
      !props.loading && choices.value.length === 0 && h("p", { class: "template-form-hint" }, "当前目录没有可选成员。"),
      extra.value.length > 0 && h("div", { class: "template-ability-group" }, [
        h("h4", "已选但当前目录未列出的成员"),
        ...extra.value.map((item) => h("div", { key: memberKey(item), class: "template-form-check" }, [
          h("span", item.member),
          h("span", { class: "template-card-badge" }, item.version ?? "内核"),
          h("span", { class: "template-card-badge" }, item.ability_type === "kernel" ? "内核成员" : "外部成员"),
          h("button", {
            type: "button", "aria-label": "移除 " + item.member,
            onClick: () => props.choose(null, false, item),
          }, "移除"),
        ])),
      ]),
    ]);
  },
});
