import { defineComponent, h, onBeforeUnmount, shallowRef } from "vue";
import { connection } from "../connection.ts";
import { t } from "../desktop/locale.ts";
import type { DirectoryNode } from "../directory.ts";
import { createHost } from "../host.ts";
import { useViews } from "../views.ts";
import { directoryStream } from "./stream.ts";

export const Page = defineComponent({
  setup() {
    const roots = shallowRef<readonly DirectoryNode[]>([]);
    const address = new URL("/observer/events", location.href).href;
    const { api, report, status } = connection(address, () => stream.connect(), () => {
      stream.close();
      report("disconnected");
    });
    const views = useViews(createHost(api), t);
    const stream = directoryStream(address, directory => {
      views.update(directory.nodes, directory.schema === 2 ? directory.epoch : undefined);
      roots.value = directory.nodes.filter(node => !node.parent);
    }, report);

    function retry() {
      stream.close();
      stream.connect();
    }

    stream.connect();
    onBeforeUnmount(stream.close);
    return () => {
      const invalid = status.value === "invalid";
      const offline = !roots.value.length && (status.value === "reconnecting" || status.value === "disconnected");
      const viewsByRoot = roots.value.map(node => views.render(node));
      if (invalid || offline) {
        viewsByRoot.unshift(h("div", { key: "directory-error", class: "obs-error obs-directory-error", role: "alert" }, [
          invalid ? t.directoryInvalid : t.directoryOffline,
          h("button", { type: "button", onClick: retry }, t.retry),
        ]));
      }
      return h("main", viewsByRoot);
    };
  },
});
