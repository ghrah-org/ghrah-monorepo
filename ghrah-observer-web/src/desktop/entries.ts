import { computed } from "vue";
import { t } from "./locale.ts";
import { preferences, type Application, type PublishedNode, type Snapshot } from "./protocol.ts";
import type { Frame } from "./windows.ts";

export interface Entry {
  readonly key: string;
  readonly title: string;
  readonly node?: PublishedNode;
  readonly app?: Application;
  readonly frame?: Frame;
}

export interface Actions {
  open(item: Entry): void;
  exit(item: Entry): void;
  toggle(item: Entry): void;
  disabled(item: Entry): boolean;
  canExit(): boolean;
}

/** 从同一目录、应用列表和本地布局构造只读入口，不从下载地址推断组件身份。 */
export function useEntries(current: () => Snapshot | undefined, lookup: (id: string) => Frame | undefined) {
  return computed(() => {
    const snapshot = current();
    const roots = snapshot?.nodes.filter(node => !node.parent) ?? [];
    const apps = new Map(snapshot?.apps.map(app => [app.entry, app]));
    const items: Entry[] = roots.map(node => ({
      key: node.publication, node,
      title: node.component.charAt(0).toUpperCase() + node.component.slice(1),
    }));
    items.push({ key: preferences, title: t.settings });
    return items.map(item => {
      const app = apps.get(item.key);
      const frame = app?.window ? lookup(app.window) : undefined;
      return { ...item, app, frame };
    });
  });
}
