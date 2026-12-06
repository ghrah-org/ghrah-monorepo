import type { PropType } from "vue";
import { defineComponent, h, onUnmounted, ref, shallowRef, watch } from "vue";
import type { ManagementApi } from "./api.ts";

const windows = [
  { value: "24h", title: "最近 24 小时" },
  { value: "7d", title: "最近 7 天" },
  { value: "all", title: "全部已记录时间" },
] as const;

interface Counts {
  calls: number;
  measured_calls: number;
  input_tokens: number | null;
  output_tokens: number | null;
  cache_read_tokens: number | null;
  cache_write_tokens: number | null;
  cache_read_calls: number;
  cache_write_calls: number;
}

interface ModelCounts extends Counts {
  endpoint: string | null;
  model: string | null;
}

interface Report {
  totals: Counts;
  models: ModelCounts[];
  models_truncated: boolean;
  rooms: { room_id: string; name: string }[];
  rooms_truncated: boolean;
}

function record(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) return value as Record<string, unknown>;
  throw new TypeError("用量回执格式无效");
}

function count(value: unknown): number {
  if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) return value;
  throw new TypeError("Token 计量数值无效");
}

function counts(value: unknown): Counts {
  const row = record(value);
  const nullable = (value: unknown) => value === null ? null : count(value);
  return {
    calls: count(row.calls), measured_calls: count(row.measured_calls),
    input_tokens: nullable(row.input_tokens), output_tokens: nullable(row.output_tokens),
    cache_read_tokens: nullable(row.cache_read_tokens), cache_write_tokens: nullable(row.cache_write_tokens),
    cache_read_calls: count(row.cache_read_calls), cache_write_calls: count(row.cache_write_calls),
  };
}

function decode(value: unknown): Report {
  const data = record(value);
  if (!Array.isArray(data.rooms) || !Array.isArray(data.models)) throw new TypeError("用量列表格式无效");
  return {
    totals: counts(data.totals),
    models: data.models.map((value) => {
      const row = record(value);
      return {
        ...counts(row),
        endpoint: typeof row.endpoint === "string" ? row.endpoint : null,
        model: typeof row.model === "string" ? row.model : null,
      };
    }),
    models_truncated: data.models_truncated === true,
    rooms: data.rooms.map((value) => {
      const room = record(value);
      if (typeof room.room_id !== "string" || typeof room.name !== "string") {
        throw new TypeError("用量 Room 格式无效");
      }
      return { room_id: room.room_id, name: room.name };
    }),
    rooms_truncated: data.rooms_truncated === true,
  };
}

const format = new Intl.NumberFormat("zh-CN");

function quantity(value: number | null) {
  return value === null ? "暂无计量" : format.format(value);
}

function summary(row: Counts) {
  const metrics: [string, number | null][] = [
    ["输入 Token", row.input_tokens],
    ["输出 Token", row.output_tokens],
    ["合计 Token", row.input_tokens === null || row.output_tokens === null ? null : row.input_tokens + row.output_tokens],
    ["缓存读取 Token", row.cache_read_tokens],
    ["缓存写入 Token", row.cache_write_tokens],
  ];
  return h("dl", { class: "project-agent-usage-counts" }, metrics.map(([title, value]) => h("div", { key: title }, [
    h("dt", title), h("dd", quantity(value)),
  ])));
}

export const AgentUsage = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    projectId: { type: String, required: true },
    agentId: { type: String, required: true },
  },
  setup(props) {
    const expanded = ref(false);
    const window = ref("7d");
    const room = ref("");
    const rooms = shallowRef<Report["rooms"]>([]);
    const report = shallowRef<Report>();
    const loading = ref(false);
    const error = ref(false);
    let request: AbortController | undefined;

    async function read() {
      request?.abort();
      const current = new AbortController();
      request = current;
      report.value = undefined;
      loading.value = true;
      error.value = false;
      try {
        const result = decode(await props.api.call("project-agent-usage", {
          project_id: props.projectId, agent_id: props.agentId, window: window.value, room_id: room.value || null,
        }, current.signal));
        if (!current.signal.aborted) {
          report.value = result;
          if (!room.value) rooms.value = result.rooms;
        }
      } catch {
        if (!current.signal.aborted) error.value = true;
      } finally {
        if (!current.signal.aborted) loading.value = false;
      }
    }

    watch([expanded, window, room], ([open]) => {
      if (open) void read();
      else request?.abort();
    });
    onUnmounted(() => { request?.abort(); });

    return () => h("details", {
      class: "project-agent-usage",
      onToggle: (event: Event) => { expanded.value = (event.currentTarget as HTMLDetailsElement).open; },
    }, [
      h("summary", "Token 用量"),
      expanded.value ? h("section", { class: "project-agent-usage-body", "aria-label": "Token 用量", "aria-busy": loading.value }, [
        h("div", { class: "project-agent-usage-options" }, [
          h("label", ["统计时段", h("select", {
            value: window.value,
            onChange: (event: Event) => { window.value = (event.target as HTMLSelectElement).value; },
          }, windows.map(({ value, title }) => h("option", { value }, title)))]),
          h("label", ["Room 会话", h("select", {
            value: room.value,
            onChange: (event: Event) => { room.value = (event.target as HTMLSelectElement).value; },
          }, [
            h("option", { value: "" }, "全部会话"),
            ...rooms.value.map(({ name, room_id }) => h("option", { key: room_id, value: room_id }, name)),
          ])]),
          h("button", { type: "button", disabled: loading.value, onClick: read }, "刷新用量"),
        ]),
        loading.value && h("p", { role: "status" }, "正在读取 Token 用量…"),
        error.value && h("p", { role: "alert" }, "无法读取 Token 用量，可点击刷新重试。"),
        report.value && renderReport(report.value),
      ]) : null,
    ]);
  },
});

function renderReport(report: Report) {
  const totals = report.totals;
  const missing = totals.calls - totals.measured_calls;
  return [
    report.rooms_truncated && h("p", "Room 选择器显示最近有回执的 50 个 Room。"),
    totals.calls === 0 ? h("p", "此时段暂无模型回执。") : [
      summary(totals),
      h("p", `已计量 ${totals.measured_calls} 次模型回执${missing ? `，另有 ${missing} 次缺少计量` : ""}。`),
      h("p", "缓存用量已包含在输入 Token 中。各项仅汇总收到的计量。"),
      (totals.cache_read_calls < totals.measured_calls || totals.cache_write_calls < totals.measured_calls) &&
        h("p", "部分模型回执缺少缓存明细。"),
    ],
    report.models.length ? h("details", [
      h("summary", "按模型端点"),
      h("ul", report.models.map((group) => h("li", { key: JSON.stringify([group.endpoint, group.model]) }, [
        h("strong", [group.endpoint ?? "未标注端点", group.model ? ` · ${group.model}` : ""]),
        summary(group),
      ]))),
      report.models_truncated && h("p", "显示回执最多的 20 个端点和模型。"),
    ]) : null,
    h("p", "统计从启用用量记录后开始，只涵盖已收到的模型回执。"),
  ];
}
