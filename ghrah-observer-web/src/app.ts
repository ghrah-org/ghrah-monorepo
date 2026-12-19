import { createApp, defineComponent, h, onUnmounted, shallowRef } from "vue";
import { Desktop } from "./desktop/shell.ts";
import { t } from "./desktop/locale.ts";
import { connection } from "./connection.ts";
import type { DirectoryNode } from "./directory.ts";
import { decodeDirectory } from "./directory.ts";
import { createHost } from "./host.ts";
import { useViews } from "./views.ts";

const Page = defineComponent({
  setup() {
    const roots = shallowRef<DirectoryNode[]>([]);
    let source: EventSource | undefined;
    const url = new URL("/observer/events", location.href).href;
    const { api, report } = connection(url, connect, disconnect);
    const views = useViews(createHost(api), t);

    function disconnect() {
      source?.close();
      source = undefined;
      report("disconnected");
    }
    function connect() {
      if (source) return;
      const next = new EventSource(url);
      source = next;
      next.onmessage = (event) => {
        if (source !== next) return;
        const directory = decodeDirectory(event.data);
        if (directory.status !== "ready") return report("invalid");
        views.update(directory.nodes);
        roots.value = directory.nodes.filter((node) => !node.parent && node.slot === "main");
        report("connected");
      };
      next.onerror = () => { if (source === next) report("reconnecting"); };
      report("connecting");
    }
    connect();
    onUnmounted(() => { source?.close(); source = undefined; });
    return () => h("main", roots.value.map((node) => views.render(node)));
  },
});

createApp(location.pathname === "/desktop" ? Desktop : Page).mount("#app");
