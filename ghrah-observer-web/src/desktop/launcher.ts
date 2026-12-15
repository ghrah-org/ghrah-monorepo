import { h, nextTick, reactive, ref } from "vue";
import { icon } from "./art.ts";
import { t } from "./locale.ts";
import type { Entry, Actions } from "./entries.ts";
import { badge } from "./badge.ts";
import { preferences } from "./protocol.ts";

export function useLauncher(actions: Actions, dismiss: () => void) {
  const query = ref("");
  const unpinned = reactive(new Set<string>());
  const search = ref<HTMLInputElement>();
  function focus() {
    query.value = "";
    void nextTick(() => search.value?.focus());
  }
  function open(item: Entry) {
    dismiss();
    actions.open(item);
  }
  function shortcut(item: Entry) {
    return h("button", {
      key: item.key, title: item.title, disabled: actions.disabled(item), onClick: () => open(item),
    }, [badge(item), h("span", item.title)]);
  }

  function launcherItem(item: Entry) {
    // 偏好按入口名保存，启动命令始终使用当前发布标识。
    const name = item.node?.id ?? preferences;
    const pinned = !unpinned.has(name);
    const label = (pinned ? t.unpin : t.pin) + item.title;
    return h("div", { key: item.key }, [
      shortcut(item),
      h("button", { class: "obs-pin", title: label, "aria-label": label, "aria-pressed": pinned,
        onClick() {
          if (pinned) unpinned.add(name);
          else unpinned.delete(name);
        },
      }, [icon("pin")]),
    ]);
  }

  function launcher(entries: Entry[]) {
    const matched = entries.filter(item => (item.title + " " + (item.node?.id ?? ""))
      .toLowerCase().includes(query.value.trim().toLowerCase()));
    return h("section", { class: "obs-popup obs-launcher", id: "obs-launcher", "aria-label": t.launcher }, [
      h("label", [icon("search"), h("input", {
        ref: search, placeholder: t.search, "aria-label": t.search, value: query.value,
        onInput: (e: Event) => { query.value = (e.target as HTMLInputElement).value; },
        onKeydown(e: KeyboardEvent) {
          const first = matched[0];
          if (e.key === "Enter" && !e.isComposing && first && !actions.disabled(first)) open(first);
        },
      })]),
      matched.length ? h("div", matched.map(launcherItem)) : h("p", t.noMatch),
    ]);
  }

  return { render: launcher, shortcut, focus,
    pinned: (item: Entry) => !!item.app || !unpinned.has(item.node?.id ?? preferences),
  };
}
