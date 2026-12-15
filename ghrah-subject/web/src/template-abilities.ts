import type { PropType } from "vue";
import { defineComponent, h, ref, watch } from "vue";
import type { AbilityChoice, AbilityRef, AbilityRequirement } from "./template-client.ts";
import { memberKey } from "./template-client.ts";

const kinds = { operation: "Operation", skill: "Skill" };
const requirements: Record<AbilityRequirement, string> = {
  conversation_model: "需要支持纯文本回复的模型",
  branch_context: "需要分支历史上下文",
};

function groupOf(item: { package: string; version: string }) {
  return item.package + "@" + item.version;
}

function requirementLabel(choice: AbilityChoice | undefined) {
  if (choice?.requirement) {
    return h("span", { class: "template-card-badge" }, requirements[choice.requirement]);
  }
}

interface Row {
  package: string;
  version: string;
}

export default defineComponent({
  props: {
    choices: { type: Array as PropType<AbilityChoice[]>, required: true },
    selected: { type: Array as PropType<AbilityRef[]>, required: true },
    loading: Boolean,
    failure: String,
    retry: { type: Function as PropType<() => void>, required: true },
    onValid: { type: Function as PropType<(valid: boolean) => void>, required: true },
    defaultBinding: {
      type: Function as PropType<(ref: AbilityRef, name: string | null) => void>,
      required: true,
    },
    choose: {
      type: Function as PropType<(choice: AbilityRef, checked: boolean) => void>,
      required: true,
    },
  },
  setup(props) {
    const rows = ref<Row[]>([]);
    const whole = ref<Record<string, boolean>>({});

    function addGroup(packageName: string, version: string) {
      const key = packageName + "@" + version;
      if (rows.value.some((row) => groupOf(row) === key)) return;
      rows.value = [...rows.value, { package: packageName, version }];
    }

    function members(row: Row) {
      const key = groupOf(row);
      return props.choices.filter((choice) => groupOf(choice) === key);
    }

    function selectedIn(row: Row) {
      const key = groupOf(row);
      return props.selected.filter((item) => groupOf(item) === key);
    }

    function extras(row: Row) {
      const known = new Set(members(row).map(memberKey));
      return selectedIn(row).filter((item) => !known.has(memberKey(item)));
    }

    function groupOptions() {
      const seen = new Map<string, Row>();
      for (const choice of props.choices) {
        const key = groupOf(choice);
        if (!seen.has(key)) seen.set(key, { package: choice.package, version: choice.version });
      }
      return [...seen.values()];
    }

    // 从已选成员恢复能力包行；编辑已有模板时由此回填。
    watch(
      () => props.selected,
      (items) => {
        for (const item of items) addGroup(item.package, item.version);
        for (const row of rows.value) {
          const key = groupOf(row);
          if (whole.value[key] === undefined) whole.value[key] = false;
        }
      },
      { immediate: true },
    );

    // 每个能力包行必须整包，或至少勾选一个成员；空行不算完成。
    watch(
      [rows, () => props.selected, () => props.choices],
      () => {
        const valid = rows.value.every((row) => {
          const key = groupOf(row);
          if (whole.value[key]) return true;
          return selectedIn(row).length > 0;
        });
        props.onValid(valid);
      },
      { immediate: true, deep: true },
    );

    function toggleWhole(row: Row, value: boolean) {
      const key = groupOf(row);
      whole.value[key] = value;
      for (const choice of members(row)) {
        const checked = selectedIn(row).some((item) => memberKey(item) === memberKey(choice));
        if (value !== checked) props.choose(choice, value);
      }
    }

    function removeRow(row: Row) {
      for (const item of selectedIn(row)) props.choose(item, false);
      rows.value = rows.value.filter((item) => item !== row);
    }

    function changePackage(row: Row, value: string) {
      const target = groupOptions().find((item) => groupOf(item) === value);
      if (!target) return;
      for (const item of selectedIn(row)) props.choose(item, false);
      const index = rows.value.indexOf(row);
      rows.value = rows.value.map((item, at) => (at === index ? target : item));
      if (whole.value[value] === undefined) whole.value[value] = false;
    }

    function addRow() {
      const used = new Set(rows.value.map(groupOf));
      const target = groupOptions().find((item) => !used.has(groupOf(item)));
      if (target) addGroup(target.package, target.version);
    }

    function disabled() {
      return props.loading === true || Boolean(props.failure);
    }

    return () => {
      const known = new Map(props.choices.map((choice) => [memberKey(choice), choice]));
      return h("fieldset", { class: "template-form-group" }, [
        h("legend", "能力包"),
        h("p", { class: "template-form-hint" },
          "选择这个 Agent 可以使用的能力包，勾选需要的 operation 与 skill；也可以勾「整包」申请全部成员。conversation、end_task 这类控制成员始终存在，无需列出。"),
        props.failure && h("p", { class: "templates-alert", role: "alert" }, props.failure),
        props.loading && h("p", { role: "status" }, "正在读取能力目录…"),
        props.loading || props.failure
          ? h("button", { type: "button", disabled: props.loading, onClick: props.retry }, "刷新能力候选")
          : null,
        rows.value.length === 0 && !props.loading && !props.failure &&
          h("p", { class: "template-form-hint" }, "还没有选择能力包。点下方「添加能力包」开始选择。"),
        rows.value.map((row) => {
          const key = groupOf(row);
          const options = groupOptions();
          const available = members(row);
          const ops = available.filter((item) => item.kind === "operation");
          const skills = available.filter((item) => item.kind === "skill");
          const extra = extras(row);
          const selectedKeys = new Set(selectedIn(row).map(memberKey));
          return h("div", { class: "template-form-package", key }, [
            h("div", { class: "template-package-head" }, [
              h("label", { class: "template-form-field" }, [
                h("span", "能力包"),
                h("select", {
                  value: key, disabled: disabled(),
                  onChange: (event: Event) => {
                    if (event.currentTarget instanceof HTMLSelectElement) {
                      changePackage(row, event.currentTarget.value);
                    }
                  },
                }, [
                  !options.some((item) => groupOf(item) === key) &&
                    h("option", { value: key }, key + "（目录中不可用）"),
                  ...options.map((item) =>
                    h("option", { value: groupOf(item) }, item.package + " v" + item.version)),
                ]),
              ]),
              h("label", { class: "template-form-check" }, [
                h("input", {
                  type: "checkbox", checked: whole.value[key] === true, disabled: disabled(),
                  onChange: (event: Event) => {
                    if (event.currentTarget instanceof HTMLInputElement) {
                      toggleWhole(row, event.currentTarget.checked);
                    }
                  },
                }), "整包",
              ]),
              h("button", {
                type: "button", class: "template-package-remove", disabled: disabled(),
                onClick: () => removeRow(row),
              }, "移除"),
            ]),
            !whole.value[key] && h("div", { class: "template-form-ops" }, [
              h("span", { class: "template-form-ops-title" }, "operation"),
              ops.length === 0
                ? h("p", { class: "template-form-hint" }, "该包没有暴露 operation，或定义无法读取。")
                : ops.map((choice) => h("label", { class: "template-form-check", key: memberKey(choice) }, [
                  h("input", {
                    type: "checkbox", checked: selectedKeys.has(memberKey(choice)), disabled: disabled(),
                    onChange: (event: Event) => {
                      if (event.currentTarget instanceof HTMLInputElement) {
                        props.choose(choice, event.currentTarget.checked);
                      }
                    },
                  }),
                  h("span", { title: choice.description }, choice.member),
                  h("span", { class: "template-card-badge" }, kinds[choice.kind]),
                  requirementLabel(choice),
                ])),
            ]),
            !whole.value[key] && h("div", { class: "template-form-ops" }, [
              h("span", { class: "template-form-ops-title" }, "skill"),
              skills.length === 0
                ? h("p", { class: "template-form-hint" }, "该包没有 skill。")
                : skills.map((choice) => h("label", { class: "template-form-check", key: memberKey(choice) }, [
                  h("input", {
                    type: "checkbox", checked: selectedKeys.has(memberKey(choice)), disabled: disabled(),
                    onChange: (event: Event) => {
                      if (event.currentTarget instanceof HTMLInputElement) {
                        props.choose(choice, event.currentTarget.checked);
                      }
                    },
                  }),
                  h("span", { title: choice.description }, choice.member),
                  h("span", { class: "template-card-badge" }, kinds[choice.kind]),
                  requirementLabel(choice),
                ])),
            ]),
            extra.length > 0 && h("div", { class: "template-form-ops" }, [
              h("span", { class: "template-form-ops-title" }, "目录中不可用的成员"),
              ...extra.map((item) => h("span", { key: memberKey(item), class: "template-card-badge" },
                item.package + " · " + item.version + " · " + item.member + "（不可用）")),
            ]),
          ]);
        }),
        h("button", {
          type: "button", disabled: disabled() || groupOptions().length === rows.value.length,
          onClick: addRow,
        }, "添加能力包"),
        selectedBindable().length > 0 && h("details", { class: "template-bindings" }, [
          h("summary", "已选成员的默认绑定"),
          h("p", { class: "template-form-hint" },
            "只有绑定的成员把完整 schema 常驻模型上下文；其余成员仍可被发现，创建后模型可自行绑定或解绑。"),
          h("ul", { class: "template-selected", "aria-label": "已选成员" },
            selectedBindable().map((ref) => {
              const choice = known.get(memberKey(ref));
              return h("li", { key: memberKey(ref) }, [
                h("span", ref.package + " · " + ref.version + " · " + ref.member),
                requirementLabel(choice),
                h("label", [
                  h("input", {
                    type: "checkbox", checked: ref.default_binding != null,
                    onChange: (event: Event) => {
                      if (event.currentTarget instanceof HTMLInputElement) {
                        props.defaultBinding(ref, event.currentTarget.checked ? ref.member : null);
                      }
                    },
                  }),
                  "默认绑定 " + ref.member,
                ]),
                h("label", [
                  "默认工具名 " + ref.member,
                  h("input", {
                    value: ref.default_binding ?? "", required: ref.default_binding != null,
                    pattern: "[A-Za-z0-9_\\-]{1,64}",
                    onInput: (event: Event) => {
                      if (event.currentTarget instanceof HTMLInputElement) {
                        props.defaultBinding(ref, event.currentTarget.value);
                      }
                    },
                  }),
                ]),
              ]);
            })),
        ]),
      ]);
    };

    function selectedBindable() {
      const known = new Map(props.choices.map((choice) => [memberKey(choice), choice]));
      return props.selected.filter((ref) => {
        const choice = known.get(memberKey(ref));
        return (choice?.declarable && choice?.bindable) || ref.default_binding != null;
      });
    }
  },
});
