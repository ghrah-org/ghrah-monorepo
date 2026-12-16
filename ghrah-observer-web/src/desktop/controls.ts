import { onMounted, onUnmounted, ref } from "vue";
import type { Actions, Entry } from "./entries.ts";
import { useLauncher } from "./launcher.ts";
import { useTray } from "./tray.ts";
import { dock } from "./dock.ts";

/** 只协调互斥弹层、外部点击和焦点归还，不写入应用或窗口状态。 */
export function useControls(actions: Actions) {
  const panel = ref<"launcher" | "tray" | null>(null);

  let trigger: HTMLElement | null = null;
  const launcher = useLauncher(actions, dismiss);
  const bar = useTray(actions, dismiss);
  function dismiss() {
    if (!panel.value) return;
    panel.value = null;
    trigger?.focus();
  }
  function toggle(name: "launcher" | "tray", event: MouseEvent) {
    if (name === panel.value) return dismiss();
    trigger = event.currentTarget as HTMLElement;
    panel.value = name;
    if (name === "launcher") launcher.focus();
  }
  function outside(event: Event) {
    if (!(event.target as Element).closest(".obs-popup,[aria-controls^=obs-]")) panel.value = null;
  }
  function escape(event: KeyboardEvent) {
    if (event.key === "Escape" && !event.isComposing) dismiss();
  }
  onMounted(() => {
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("keydown", escape);
  });
  onUnmounted(() => {
    document.removeEventListener("pointerdown", outside, true);
    document.removeEventListener("keydown", escape);
  });
  return {
    bar: (items: Entry[], title: string, online: boolean) =>
      bar(items, title, online, panel.value === "tray", e => toggle("tray", e)),
    launcher: (items: Entry[]) => panel.value === "launcher" ? launcher.render(items) : null,
    dock: (items: Entry[], front?: string) => dock(items.filter(launcher.pinned), actions, front,
      panel.value === "launcher", e => toggle("launcher", e)),
    shortcut: launcher.shortcut,
  };
}
