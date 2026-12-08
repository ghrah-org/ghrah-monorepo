import { computed, defineComponent, h, reactive, ref } from "vue";
import type { PropType } from "vue";
import type { AskAnswer, HumanInput } from "./human-input-data.ts";

export const HumanInputForm = defineComponent({
  props: {
    request: { type: Object as PropType<HumanInput>, required: true },
    canRespond: Boolean,
    respond: { type: Function as PropType<(answers: AskAnswer[] | null) => Promise<void>>, required: true },
  },
  setup(props) {
    const text = reactive(new Map<string, string>());
    const selections = reactive(new Map<string, string[]>());
    const busy = ref(false);
    const done = ref(false);
    const error = ref("");
    const available = computed(() => props.canRespond && !busy.value && !done.value);
    const draft = computed(() => props.request.questions.map((question): AskAnswer => {
      const id = question.id;
      const value = (text.get(id) ?? "").trim();
      if (question.kind === "text") return { id, text: value };
      return { id, selected: selections.get(id) ?? [], ...(value ? { other: value } : {}) };
    }));
    const complete = computed(() => draft.value.every((answer) =>
      "text" in answer ? Boolean(answer.text) : Boolean(answer.selected.length || answer.other),
    ));

    async function submit(answers: AskAnswer[] | null) {
      if (!available.value || (answers && !complete.value)) return;
      busy.value = true;
      error.value = "";
      try {
        await props.respond(answers);
        done.value = true;
      } catch (failure) {
        const code = failure instanceof Error && "code" in failure ? failure.code : null;
        error.value = code === "IDEMPOTENCY_CONFLICT" ? "此提问已有答复。"
          : code === "ROOM_READ_ONLY" || code === "ACCESS_DENIED" ? "当前无法答复此提问。"
          : code === "INVALID_ARGUMENT" ? "请核对答复内容和长度。"
          : "暂时无法提交答复，请重试。";
      } finally {
        busy.value = false;
      }
    }

    function updateText(id: string, event: Event, single = false) {
      const input = event.target as HTMLInputElement | HTMLTextAreaElement;
      if (single && input.value) selections.delete(id);
      text.set(id, input.value);
    }

    return () => h("form", {
      class: "room-human-input",
      "aria-label": "答复 Agent 提问",
      onSubmit: (event: Event) => { event.preventDefault(); void submit(draft.value); },
    }, [
      ...props.request.questions.map((question) => {
        const id = question.id;
        const selected = selections.get(id) ?? [];
        return h("fieldset", { key: id, disabled: !available.value }, [
          h("legend", question.prompt),
          question.kind === "text"
            ? h("textarea", {
                "aria-label": question.prompt, rows: 2, maxlength: 512, value: text.get(id) ?? "",
                onInput: (event: Event) => updateText(id, event),
              })
            : [
                ...question.options.map((option) => h("label", { key: option.value }, [
                  h("input", {
                    type: question.multiple ? "checkbox" : "radio",
                    name: `${props.request.request_id}-${id}`,
                    checked: selected.includes(option.value),
                    onChange: (event: Event) => {
                      if (!question.multiple) {
                        text.delete(id);
                        selections.set(id, [option.value]);
                      } else {
                        const checked = (event.target as HTMLInputElement).checked;
                        selections.set(id, checked ? [...selected, option.value]
                          : selected.filter((value) => value !== option.value));
                      }
                    },
                  }),
                  h("span", [option.label, option.description && h("small", option.description)]),
                ])),
                question.allow_other && h("label", [
                  "其他答案", h("input", {
                    type: "text", maxlength: 512, value: text.get(id) ?? "",
                    onInput: (event: Event) => updateText(id, event, !question.multiple),
                  }),
                ]),
              ],
        ]);
      }),
      props.canRespond && h("div", { class: "project-agent-actions" }, [
        h("button", { type: "submit", disabled: !available.value || !complete.value }, "提交答复"),
        h("button", { type: "button", disabled: !available.value, onClick: () => void submit(null) }, "取消提问"),
      ]),
      error.value && h("p", { role: "alert" }, error.value),
    ]);
  },
});
