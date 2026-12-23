/** 质检模块的页面内路由与纯展示映射；不访问宿主或网络。 */
export interface NewInspectionPrefill {
  readonly kind: string;
  readonly id: string;
  readonly digest: string;
  readonly policyId: string;
}

export type QualityScreen =
  | { readonly name: "list" }
  | { readonly name: "new"; readonly prefill?: NewInspectionPrefill }
  | { readonly name: "detail"; readonly id: string };

export type Tone = "neutral" | "info" | "success" | "warning" | "danger";

const QUALITY_PREFIX = "#/quality";

/** 解析本模块命名的 hash，不认识的路由安全回到列表。 */
export function parseQualityHash(hash: string): QualityScreen {
  if (!hash.startsWith(QUALITY_PREFIX)) return { name: "list" };
  const rest = hash.slice(QUALITY_PREFIX.length);
  if (rest.startsWith("/detail/")) {
    let id = rest.slice("/detail/".length);
    try {
      id = decodeURIComponent(id);
    } catch {
      return { name: "list" };
    }
    return id ? { name: "detail", id } : { name: "list" };
  }
  if (rest === "/new" || rest.startsWith("/new?")) {
    const query = new URLSearchParams(rest.includes("?") ? rest.slice(rest.indexOf("?") + 1) : "");
    const kind = query.get("kind") ?? "";
    const id = query.get("id") ?? "";
    const digest = query.get("digest") ?? "";
    const policyId = query.get("policy") ?? "";
    return kind || id || digest || policyId ? { name: "new", prefill: { kind, id, digest, policyId } } : { name: "new" };
  }
  return { name: "list" };
}

/** 生成稳定的模块内 hash。 */
export function qualityHash(screen: QualityScreen): string {
  if (screen.name === "detail") return `${QUALITY_PREFIX}/detail/${encodeURIComponent(screen.id)}`;
  if (screen.name === "new") {
    const prefill = screen.prefill;
    if (!prefill) return `${QUALITY_PREFIX}/new`;
    const query = new URLSearchParams({ kind: prefill.kind, id: prefill.id, digest: prefill.digest, policy: prefill.policyId });
    return `${QUALITY_PREFIX}/new?${query.toString()}`;
  }
  return QUALITY_PREFIX;
}

const STATUS_LABELS: Readonly<Record<string, string>> = {
  queued: "排队中",
  running: "检查中",
  succeeded: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

const VERDICT_LABELS: Readonly<Record<string, string>> = { pass: "通过", reject: "拒绝", inconclusive: "无结论" };

const ADVISOR_LABELS: Readonly<Record<string, string>> = {
  pending: "等待中",
  not_required: "未启用",
  not_run_due_to_reject: "未调用",
  running: "审阅中",
  succeeded: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

const STAGE_LABELS: Readonly<Record<string, string>> = {
  queued: "等待 Worker 领取",
  fetching: "读取不可变快照",
  deterministic: "执行确定性检查",
  finalizing: "生成不可变报告",
  advisor: "等待文本顾问",
};

const SEVERITY_LABELS: Readonly<Record<string, string>> = {
  error: "阻断错误",
  warn: "警告",
  warning: "警告",
  high: "高严重度",
  medium: "中严重度",
  low: "低严重度",
  info: "提示",
};

const VALIDITY_LABELS: Readonly<Record<string, string>> = { fresh: "有效", expired: "已过期" };

function lookup(map: Readonly<Record<string, string>>, value: string | null | undefined, fallback = "未知"): string {
  if (!value) return fallback;
  return map[value] ?? value;
}

export function statusLabel(status: string): string {
  return lookup(STATUS_LABELS, status);
}

export function verdictLabel(verdict: string | null | undefined): string {
  return verdict ? lookup(VERDICT_LABELS, verdict) : "未出结论";
}

export function advisorLabel(status: string): string {
  return lookup(ADVISOR_LABELS, status);
}

export function stageLabel(stage: string): string {
  return lookup(STAGE_LABELS, stage);
}

export function severityLabel(severity: string): string {
  return lookup(SEVERITY_LABELS, severity);
}

export function validityLabel(validity: string | null | undefined): string {
  return validity ? lookup(VALIDITY_LABELS, validity) : "未签发";
}

export function subjectKindLabel(kind: string): string {
  if (kind === "ability_candidate") return "暂存候选";
  if (kind === "ability_version") return "已发布版本";
  return kind || "未知对象";
}

export function policyModeLabel(mode: string): string {
  if (mode === "disabled") return "确定性";
  if (mode === "required") return "需文本顾问";
  return mode || "未知策略";
}

export function statusTone(status: string): Tone {
  if (status === "succeeded") return "success";
  if (status === "failed") return "danger";
  if (status === "queued" || status === "running") return "info";
  return "neutral";
}

/** 未知结论必须保持中性，不能被误显示为通过。 */
export function verdictTone(verdict: string | null | undefined): Tone {
  if (verdict === "pass") return "success";
  if (verdict === "reject") return "danger";
  if (verdict === "inconclusive") return "warning";
  return "neutral";
}

export function advisorTone(status: string): Tone {
  if (status === "succeeded") return "success";
  if (status === "failed") return "danger";
  if (status === "running") return "info";
  return "neutral";
}

export function severityTone(severity: string): Tone {
  if (severity === "error" || severity === "high") return "danger";
  if (severity === "warn" || severity === "warning" || severity === "medium") return "warning";
  if (severity === "low" || severity === "info") return "info";
  return "neutral";
}

export function isActiveStatus(status: string): boolean {
  return status === "queued" || status === "running";
}

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

function validDate(value: string): Date | null {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** 以本地时区格式化日期时间，供详情与失效时间使用。 */
export function formatDateTime(value: string): string {
  const date = validDate(value);
  if (!date) return value || "—";
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

/** 列表里对当天、昨天使用相对日标签，其余显示日期与时间。 */
export function formatListTime(value: string, nowMs = Date.now()): string {
  const date = validDate(value);
  if (!date) return value || "—";
  const now = new Date(nowMs);
  const time = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  const dayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const dateStart = new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const dayDiff = Math.round((dayStart - dateStart) / 86_400_000);
  if (dayDiff === 0) return `今天 ${time}`;
  if (dayDiff === 1) return `昨天 ${time}`;
  const monthDay = `${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  return date.getFullYear() === now.getFullYear() ? `${monthDay} ${time}` : `${date.getFullYear()}-${monthDay} ${time}`;
}

/** 中间省略长标识，完整值保留在 title 或详情元数据中。 */
export function shortToken(value: string, head = 12, tail = 4): string {
  if (!value) return "—";
  if (value.length <= head + tail + 1) return value;
  return `${value.slice(0, head)}…${value.slice(-tail)}`;
}

export function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return "—";
  if (seconds % 3600 === 0) return `${seconds / 3600} 小时`;
  if (seconds % 60 === 0) return `${seconds / 60} 分钟`;
  return `${seconds} 秒`;
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "—";
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(bytes % (1024 * 1024) === 0 ? 0 : 1)} MiB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(bytes % 1024 === 0 ? 0 : 1)} KiB`;
  return `${bytes} B`;
}
