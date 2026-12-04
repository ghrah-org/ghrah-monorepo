import type { ObserverHost, ObserverRequestError } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef } from "vue";

interface Location {
  path: string;
  sources: string[];
}

interface Directory {
  label: string;
  owner: string;
  path: string | null;
  sources: string[];
}

interface StorageSettings {
  manifest: string | null;
  paths: Directory[];
  workspace: { allowed: Location[]; protected: Location[] };
}

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new TypeError();
  return value as Record<string, unknown>;
}

function string(value: unknown): string {
  if (typeof value !== "string" || !value.length) throw new TypeError();
  return value;
}

function list<T>(value: unknown, read: (entry: unknown) => T): T[] {
  if (!Array.isArray(value)) throw new TypeError();
  return value.map(read);
}

function location(value: unknown): Location {
  const row = object(value);
  return { path: string(row.path), sources: list(row.sources, string) };
}

function decode(value: unknown): StorageSettings {
  const report = object(value);
  const workspace = object(report.workspace);
  return {
    manifest: report.manifest === null ? null : string(report.manifest),
    paths: list(report.paths, (entry) => {
      const row = object(entry);
      return {
        label: string(row.label), owner: string(row.owner),
        path: row.path === null ? null : string(row.path), sources: list(row.sources, string),
      };
    }),
    workspace: { allowed: list(workspace.allowed, location), protected: list(workspace.protected, location) },
  };
}

function sources(values: string[]) {
  return h("ul", { class: "instance-storage-sources", "aria-label": "配置来源" },
    values.map((source) => h("li", { key: source }, source)));
}

function scope(title: string, rows: Location[], empty: string) {
  return h("section", { class: "instance-storage-group", "aria-label": title }, [
    h("h3", title),
    rows.length ? h("ul", { class: "instance-storage-list" }, rows.map((row) => h("li", {
      key: row.path,
    }, [h("code", row.path), sources(row.sources)]))) : h("p", empty),
  ]);
}

export const StorageSettingsPage = defineComponent({
  props: { host: { type: Object as PropType<ObserverHost>, required: true } },
  setup({ host }) {
    const report = shallowRef<StorageSettings>();
    const error = ref("");
    let current: AbortController | undefined;

    async function load() {
      current?.abort();
      const request = new AbortController();
      current = request;
      error.value = "";
      try {
        const response = await host.request("/api/subject/instance-storage", "GET", { signal: request.signal });
        if (!request.signal.aborted) report.value = decode(response);
      } catch (reason) {
        if (request.signal.aborted) return;
        const code = (reason as ObserverRequestError | null)?.code;
        error.value = code === "NOT_FOUND" || code === "ROUTE_UNAVAILABLE" || code === "ACCESS_DENIED"
          ? "当前发行版未开放实例目录读取。" : "无法读取当前实例的目录配置。";
      }
    }

    onMounted(() => { void load(); });
    onUnmounted(() => { current?.abort(); });

    return () => {
      const data = report.value;
      if (error.value) return h("div", [
        h("p", { role: "alert" }, error.value),
        h("button", { type: "button", onClick: load }, "重试"),
      ]);
      if (!data) return h("p", { role: "status" }, "正在读取实例目录…");
      return h("div", { class: "instance-storage" }, [
        h("p", "以下路径来自本次启动。修改发行版清单或环境变量后，下次启动生效。"),
        data.manifest && h("p", ["发行版清单 ", h("code", data.manifest)]),
        h("section", { class: "instance-storage-group", "aria-label": "生效数据路径" }, [
          h("h2", "生效数据路径"),
          h("ul", { class: "instance-storage-list" }, data.paths.map((row) => h("li", {
            key: `${row.owner}/${row.label}`,
          }, [
            h("div", { class: "instance-storage-owner" }, [h("strong", row.label), h("span", row.owner)]),
            row.path === null ? h("span", "未配置") : h("code", row.path),
            row.sources.length ? sources(row.sources) : null,
          ]))),
        ]),
        h("section", { class: "instance-storage-group", "aria-label": "Workspace 授权范围" }, [
          h("h2", "Workspace 授权范围"),
          h("p", "关联目录须位于允许根内，且不得与保护项重叠。Agent 的实际读写权限还受项目挂载和 Agent 授权约束。"),
          scope("允许关联的目录根", data.workspace.allowed, "未配置允许根，当前不能关联目录。"),
          scope("受保护的目录和文件", data.workspace.protected, "未配置保护项。"),
        ]),
      ]);
    };
  },
});
