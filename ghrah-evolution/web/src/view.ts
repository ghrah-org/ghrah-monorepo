/** 自进化真实工作区：自有路由与页面状态，只通过 host.request 调用本模块 API，绝不自动发布。 */
import { computed, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, type PropType, type VNode } from "vue";
import type { ObserverHost } from "@ghrah/observer-web/host";
import { EvolutionApi } from "./api.ts";
import { ChevronIcon, EvolutionIcon } from "./icons.ts";
import {
  EvolutionRequestError, isActiveStatus, isCandidatePending, newIdempotencyKey, validateSource, validateTarget,
  type CandidateActionInput, type CandidateSummary, type CandidateView, type EvolutionPolicy, type EvidenceSummary,
  type ExperienceUnit, type RunSummary, type RunView, type SourceInput, type TargetInput,
} from "./model.ts";
import { installEvolutionStyles } from "./styles.ts";

const v = h as unknown as (type: unknown, props?: Record<string, unknown> | null, children?: unknown) => VNode;

type Child = VNode | string | number | boolean | null | undefined;
type ScreenName = "runs" | "new" | "run" | "candidate";
interface Route { readonly name: ScreenName; readonly id: string; readonly focus: "diff" | "assessment" | "gate" | null; }
interface Filter { readonly value: string; readonly label: string; readonly tone: string; }

const FILTERS: readonly Filter[] = [
  { value: "all", label: "全部运行", tone: "" }, { value: "running", label: "进行中", tone: "blue" },
  { value: "completed", label: "已完成", tone: "green" }, { value: "failed", label: "已失败", tone: "red" },
  { value: "cancelled", label: "已取消", tone: "" },
];
const POLL_MS = 1500;
const ASSESSMENT_LABELS: Readonly<Record<string, string>> = { submitting: "提交中", pending: "等待质检", running: "检查中", queued: "排队中", passed: "通过", rejected: "拒绝", inconclusive: "无结论", completed: "已完成", failed: "执行失败", cancelled: "已取消", expired: "已过期" };
function assessmentLabel(status: string): string { return ASSESSMENT_LABELS[status] ?? "状态未知"; }
function assessmentTone(status: string): string {
  if (["passed", "completed"].includes(status)) return "green";
  if (["rejected", "failed"].includes(status)) return "red";
  if (["inconclusive", "expired"].includes(status)) return "amber";
  return ["submitting", "pending", "running", "queued"].includes(status) ? "blue" : "neutral";
}
const EVIDENCE_LABELS: Readonly<Record<string, string>> = { final: "已固定", complete: "已固定", pending: "等待固定", partial: "部分固定", failed: "提取失败" };

function parseHash(hash: string): Route {
  const raw = hash.replace(/^#/, "").split("?")[0] ?? "";
  const parts = raw.split("/").filter(Boolean).map((part) => { try { return decodeURIComponent(part); } catch { return ""; } });
  if (parts[0] === "runs" && parts[1] === "new") return { name: "new", id: "", focus: null };
  if (parts[0] === "runs" && parts[1]) return { name: "run", id: parts[1], focus: null };
  if (parts[0] === "candidates" && parts[1]) return { name: "candidate", id: parts[1], focus: null };
  return { name: "runs", id: "", focus: null };
}

function runStatus(status: string): { readonly label: string; readonly tone: string } {
  return ({
    queued: { label: "排队中", tone: "blue" }, running: { label: "运行中", tone: "blue" },
    completed: { label: "已完成", tone: "green" }, failed: { label: "失败", tone: "red" }, cancelled: { label: "已取消", tone: "neutral" },
  } as Record<string, { label: string; tone: string }>)[status] ?? { label: "状态未知", tone: "neutral" };
}
function runStage(stage: string): { readonly label: string; readonly tone: string } {
  return ({
    queued: { label: "等待调度", tone: "blue" }, evidence: { label: "读取固定证据", tone: "blue" }, extracting: { label: "提取经验单元", tone: "blue" },
    proposing: { label: "生成改进候选", tone: "blue" }, staging: { label: "暂存候选版本", tone: "blue" }, assessing: { label: "独立质检与门禁", tone: "blue" },
    cancelling: { label: "正在取消运行", tone: "amber" }, completed: { label: "运行已完成", tone: "green" }, failed: { label: "运行失败", tone: "red" }, cancelled: { label: "已取消", tone: "neutral" },
  } as Record<string, { label: string; tone: string }>)[stage] ?? { label: "等待运行", tone: "neutral" };
}
function candidateState(state: string): { readonly label: string; readonly tone: string } {
  return ({
    invalid: { label: "候选不可用", tone: "red" }, stage_failed: { label: "暂存失败", tone: "red" }, staging: { label: "正在暂存", tone: "blue" }, blocked: { label: "等待放行", tone: "amber" },
    assessing: { label: "质检中", tone: "blue" }, awaiting_review: { label: "待人工决策", tone: "amber" }, approved: { label: "已批准", tone: "green" },
    publishing: { label: "发布处理中", tone: "blue" }, published: { label: "已发布", tone: "green" }, review_rejected: { label: "人工拒绝", tone: "red" },
  } as Record<string, { label: string; tone: string }>)[state] ?? { label: "状态未知", tone: "neutral" };
}
function stageStep(stage: string, status: string): number {
  if (status === "completed") return 4;
  return ({ queued: 0, evidence: 0, extracting: 1, proposing: 1, staging: 1, assessing: 2, cancelling: 0 } as Record<string, number>)[stage] ?? 0;
}
function executionState(view: CandidateView): string { return view.stage.execution_state ?? view.stage.state; }
function displayState(view: CandidateView): string {
  const execution = executionState(view);
  return execution === "invalid" || execution === "stage_failed" ? execution : view.stage.state;
}
function generationLabel(generator: string): string { return generator.toLowerCase().startsWith("deterministic") ? "确定性" : "受管生成"; }
function shortId(value: string | null | undefined, max = 22): string { if (!value) return "—"; return value.length > max ? `${value.slice(0, Math.ceil(max / 2))}…${value.slice(-Math.floor(max / 4))}` : value; }
function dateLabel(value: string): string { const date = new Date(value); return Number.isNaN(date.getTime()) ? value || "—" : date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }); }
function errorText(cause: unknown): string {
  if (cause instanceof EvolutionRequestError) return `${cause.message}${cause.code !== "REQUEST_FAILED" ? `（${cause.code}）` : ""}`;
  if (cause instanceof Error) return cause.message || "请求失败";
  return "请求失败，请稍后重试";
}
function pill(label: string, tone = ""): VNode { return v("span", { class: `evo-pill ${tone}`.trim() }, label); }
function button(label: string, onClick: () => void, options: { readonly primary?: boolean; readonly danger?: boolean; readonly ghost?: boolean; readonly small?: boolean; readonly disabled?: boolean; readonly type?: "button" | "submit"; readonly key?: string } = {}): VNode {
  const classes = ["evo-btn", options.primary ? "primary" : "", options.danger ? "danger" : "", options.ghost ? "ghost" : "", options.small ? "small" : ""].filter(Boolean).join(" ");
  return v("button", { class: classes, type: options.type ?? "button", disabled: options.disabled === true, onClick, ...(options.key ? { "data-action": options.key } : {}) }, label);
}
function statusPill(value: string, tone: string): VNode { return pill(value, tone); }
function noticeBox(message: string, tone: "info" | "" = ""): VNode { return v("div", { class: `evo-alert ${tone}`.trim(), role: tone === "info" ? "status" : "alert" }, message); }

const View = defineComponent({
  name: "EvolutionView",
  props: { host: { type: Object as PropType<ObserverHost>, required: true } },
  setup(props) {
    installEvolutionStyles();
    const api = new EvolutionApi(props.host);
    const route = ref<Route>(parseHash(window.location.hash));
    const statusFilter = ref("all");
    const runs = ref<{ readonly items: readonly RunSummary[]; readonly next_cursor: string | null }>({ items: [], next_cursor: null });
    const policies = ref<readonly EvolutionPolicy[]>([]);
    const run = ref<RunView | null>(null);
    const candidate = ref<CandidateView | null>(null);
    const candidateLabel = ref("");
    const loading = ref(true);
    const refreshing = ref(false);
    const error = ref("");
    const notice = ref("");
    const policyNotice = ref("");
    const cancelOpen = ref(false);
    const cancelKey = ref("");
    const actionKey = ref("");
    const actionKind = ref<"approve" | "reject" | "publish" | "reassess" | "cancel" | "">("");
    const actionNote = ref("");
    const pendingAction = ref<"approve" | "reject" | "publish" | "reassess" | "">("");
    const actionBusy = ref(false);
    const actionError = ref("");
    const form = reactive({ project_id: "", agent_id: "", branch_id: "", execution_generation: "1", through_turn_id: "", target_id: "", digest: "", member: "", policyId: "" });
    const submitAttempted = ref(false);
    let ticket = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let requestController: AbortController | null = null;
    let submitKey = "";
    let submitFingerprint = "";
    let disposed = false;
    const allPolicies = computed(() => policies.value);
    const generationNumber = computed(() => Number(form.execution_generation));
    const sourceInput = computed<SourceInput>(() => ({ project_id: form.project_id, agent_id: form.agent_id, branch_id: form.branch_id, execution_generation: generationNumber.value, through_turn_id: form.through_turn_id }));
    const targetInput = computed<TargetInput>(() => ({ kind: "ability_version", id: form.target_id, digest: form.digest, member: form.member }));
    const sourceErrors = computed(() => validateSource(sourceInput.value));
    const targetErrors = computed(() => validateTarget(targetInput.value));
    const formErrors = computed(() => ({ ...sourceErrors.value, ...targetErrors.value }));
    const formValid = computed(() => Object.keys(formErrors.value).length === 0 && form.policyId !== "");
    const fingerprint = () => JSON.stringify({ ...sourceInput.value, ...targetInput.value, policyId: form.policyId });
        const isCancellable = computed(() => run.value !== null && isActiveStatus(run.value.status));

    function clearTimer(): void { if (timer !== undefined) { clearTimeout(timer); timer = undefined; } }
    function go(hash: string): void { if (window.location.hash === hash) { route.value = parseHash(hash); void load(); } else { window.location.hash = hash; } }
    function onHashChange(): void {
      route.value = parseHash(window.location.hash);
      cancelOpen.value = false; cancelKey.value = ""; pendingAction.value = ""; actionKind.value = ""; actionKey.value = ""; actionError.value = ""; actionNote.value = "";
      notice.value = ""; error.value = ""; run.value = null; candidate.value = null; loading.value = true;
      void load();
    }
    function schedulePolling(currentTicket: number): void {
      clearTimer();
      timer = setTimeout(() => { if (!disposed && ticket === currentTicket) void load(true); }, POLL_MS);
    }
    async function load(silent = false): Promise<void> {
      clearTimer();
      const current = ++ticket;
      requestController?.abort();
      const controller = new AbortController();
      requestController = controller;
      if (!silent) { loading.value = true; error.value = ""; } else { refreshing.value = true; }
      try {
        let again = false;
        if (route.value.name === "runs") {
          runs.value = await api.listRuns({ status: statusFilter.value, limit: 50 }, controller.signal);
        } else if (route.value.name === "new") {
          policies.value = await api.listPolicies(controller.signal);
          if (!form.policyId && policies.value[0]) form.policyId = policies.value[0].id;
        } else if (route.value.name === "run") {
          const value = await api.getRun(route.value.id, controller.signal);
          run.value = value; again = isActiveStatus(value.status);
        } else {
          const value = await api.getCandidate(route.value.id, controller.signal);
          candidate.value = value; again = isCandidatePending(value);
        }
        if (current !== ticket || disposed) return;
        loading.value = false; refreshing.value = false;
        if (again) schedulePolling(current);
      } catch (cause) {
        if (current !== ticket || disposed) return;
        loading.value = false; refreshing.value = false; error.value = errorText(cause);
        if (silent) schedulePolling(current);
      }
    }
    function chooseFilter(value: string): void {
      if (statusFilter.value === value) return;
      statusFilter.value = value; notice.value = ""; void load();
    }
    function openNew(): void {
      notice.value = ""; submitAttempted.value = false; error.value = "";
      go("#/runs/new");
    }
    function onFormInput(): void { submitAttempted.value = false; policyNotice.value = ""; if (fingerprint() !== submitFingerprint) { submitKey = ""; submitFingerprint = fingerprint(); } }
    function pickPolicy(id: string): void { form.policyId = id; onFormInput(); }
    function newIdempotency(scope: string): string { return newIdempotencyKey(scope); }
    function ensureSubmitKey(): string { const now = fingerprint(); if (!submitKey || submitFingerprint !== now) { submitKey = newIdempotency("submit"); submitFingerprint = now; } return submitKey; }
    async function submitRun(): Promise<void> {
      submitAttempted.value = true; policyNotice.value = ""; error.value = "";
      if (!formValid.value) return;
      const key = ensureSubmitKey();
      loading.value = true;
      try {
        const receipt = await api.submitRun({ idempotencyKey: key, source: sourceInput.value, target: targetInput.value, policyId: form.policyId });
        submitKey = ""; submitFingerprint = ""; notice.value = receipt.created ? "运行已提交，正在读取固定证据。" : "已取得同一次提交的回执，没有重复创建运行。";
        form.target_id = ""; form.digest = ""; form.through_turn_id = "";
        go(`#/runs/${encodeURIComponent(receipt.run_id)}`);
      } catch (cause) { error.value = errorText(cause); loading.value = false; }
    }
    function openCancel(): void { cancelOpen.value = true; actionError.value = ""; if (!cancelKey.value) cancelKey.value = newIdempotency("cancel"); }
    async function confirmCancel(): Promise<void> {
      if (!run.value || actionBusy.value) return;
      actionBusy.value = true; actionError.value = "";
      try {
        const value = await api.cancelRun({ candidateId: run.value.run_id, expectedRevision: run.value.revision, idempotencyKey: cancelKey.value });
        if (value && typeof value === "object" && "run_id" in value) { run.value = value as RunView; }
        cancelOpen.value = false; cancelKey.value = ""; notice.value = "取消请求已记录；引擎会在当前阶段结束时停止，不表示已经撤销所有外部效果。"; await load(true);
      } catch (cause) { actionError.value = errorText(cause); } finally { actionBusy.value = false; }
    }
    function openCandidate(item: CandidateSummary): void { candidateLabel.value = item.headline || item.candidate_id; go(`#/candidates/${encodeURIComponent(item.candidate_id)}`); }
    function prepareAction(kind: "approve" | "reject" | "publish" | "reassess"): void {
      actionError.value = ""; pendingAction.value = kind; actionNote.value = "";
      if (actionKind.value !== kind) { actionKind.value = kind; actionKey.value = newIdempotency(kind); }
      if (kind === "reassess") void executeAction();
    }
    function noteChanged(): void { if (actionKind.value !== "") { actionKey.value = newIdempotency(actionKind.value); } }
    function closeAction(): void { if (actionBusy.value) return; pendingAction.value = ""; actionError.value = ""; actionKind.value = ""; actionKey.value = ""; actionNote.value = ""; }
    async function executeAction(): Promise<void> {
      const view = candidate.value; const kind = pendingAction.value;
      if (!view || !kind || actionBusy.value) return;
      const base: CandidateActionInput = { candidateId: view.candidate_id, expectedRevision: view.revision, idempotencyKey: actionKey.value };
      const gateDigest = view.gate?.digest ?? "";
      const reviewId = view.review?.id ?? "";
      if (kind === "reject" && !actionNote.value.trim()) { actionError.value = "请在拒绝前写明原因，便于后续追溯。"; return; }
      actionBusy.value = true; actionError.value = ""; notice.value = "";
      try {
        if (kind === "reassess") { await api.reassess(base); notice.value = "已提交重新质检；新报告到达前候选不会进入待批准状态。"; }
        else if (kind === "approve") { await api.approve({ ...base, expectedGateDigest: gateDigest, ...(actionNote.value.trim() ? { note: actionNote.value.trim() } : {}) }); notice.value = "已记录人工批准。批准只表示同意发布，仍需单独发起人工发布。"; }
        else if (kind === "reject") { await api.reject({ ...base, expectedGateDigest: gateDigest, note: actionNote.value.trim() }); notice.value = "已记录人工拒绝；系统没有发布候选。"; }
        else { await api.publish({ ...base, expectedGateDigest: gateDigest, reviewId }); notice.value = "发布请求已入队；最终结果以版本提升回执为准。"; }
        pendingAction.value = ""; actionKind.value = ""; actionKey.value = ""; actionNote.value = "";
        await load(true);
      } catch (cause) { actionError.value = errorText(cause); } finally { actionBusy.value = false; }
    }

    function renderSide(): VNode {
      const active = route.value.name;
      const counts = runs.value.items.length;
      return v("aside", { class: "evo-side", "aria-label": "自进化导航" }, [
        v("div", { class: "evo-side-head" }, [v("h2", null, "自进化"), button("新建运行", openNew, { primary: true, small: true, key: "new-run" })]),
        v("p", { class: "evo-side-kicker" }, "运行"),
        ...(active === "runs" || active === "new" || active === "run" || active === "candidate" ? FILTERS.map((item) =>
          v("button", { class: `evo-filter${active === "runs" && statusFilter.value === item.value ? " is-active" : ""}`, type: "button", "aria-current": active === "runs" && statusFilter.value === item.value ? "page" : undefined, onClick: () => { if (active === "runs") chooseFilter(item.value); else { statusFilter.value = item.value; go("#/runs"); } } }, [
            v("span", null, [v("i", { class: `evo-dot ${item.tone}`.trim(), "aria-hidden": "true" }), item.label]),
            ...(active === "runs" && item.value === "all" ? [v("span", { class: "evo-count" }, String(counts))] : item.value === "all" && active !== "runs" ? [v("span", { class: "evo-count" }, "·")] : []),
          ])) : []),
        v("div", { class: "evo-side-foot" }, [v("strong", null, [EvolutionIcon({ size: 15 }), "人在环中"]), "提议不会自动上线。候选须经独立质检、人工批准与人工发布。"]),
      ]);
    }
    function renderPipeline(): VNode {
      const steps: readonly [string, string][] = [["生成提议", "确定性 / 受管辅助"], ["独立质检", "判定与报告"], ["人工批准", "审阅候选与风险"], ["人工发布", "不会自动上线"]];
      return v("div", { class: "evo-pipeline", "aria-label": "自进化流程" }, steps.map(([title, detail], index) => v("div", { class: "evo-step" }, [v("span", { class: "evo-step-num" }, String(index + 1)), v("div", null, [v("strong", null, title), v("small", null, detail)])])));
    }
    function renderKicker(label: string): VNode { return v("div", { class: "evo-kicker" }, [EvolutionIcon({ size: 15 }), label]); }

    function renderRuns(): Child[] {
      const rows = runs.value.items.map((item) => {
        const status = runStatus(item.status); const policyId = item.policy_id || item.target_member || "—";
        return v("button", { class: "evo-entry-row", type: "button", onClick: () => { notice.value = ""; go(`#/runs/${encodeURIComponent(item.id)}`); }, "aria-label": `查看运行 ${item.id}` }, [
          v("div", { class: "evo-row-title" }, [v("span", { class: "evo-row-icon", "aria-hidden": "true" }, [EvolutionIcon({ size: 17 })]), v("div", { style: { minWidth: "0" } }, [v("strong", null, item.target_member ?? item.target_id ?? `运行 ${shortId(item.id, 14)}`), v("small", null, `${shortId(item.id, 26)} · ${dateLabel(item.updated_at)}`)] )]),
          v("div", { class: "evo-cell" }, statusPill(status.label, status.tone)),
          v("div", { class: "evo-cell" }, v("span", { class: "evo-policy-cell" }, shortId(policyId, 16))),
          v("div", { class: "evo-cell" }, item.candidate_count > 0 ? `${item.candidate_count} 项` : "—"),
          v("div", { class: "evo-cell" }, dateLabel(item.updated_at)),
          v("span", { class: "evo-chevron" }, [ChevronIcon()]),
        ]);
      });
      return [
        v("div", { class: "evo-hero" }, [v("div", null, [renderKicker("运行总览"), v("h1", null, "从真实运行中，持续改进 Agent。"), v("p", null, "从固定的执行证据生成改进候选，经独立质检与人工批准后再发布。系统不会自动上线。")]), button("新建运行", openNew, { primary: true, key: "hero-new-run" })]),
        renderPipeline(),
        error.value ? noticeBox(error.value) : null,
        notice.value ? v("div", { class: "evo-alert info", role: "status" }, notice.value) : null,
        loading.value ? v("div", { class: "evo-empty" }, "正在读取真实运行…") : v("section", null, [
          v("div", { class: "evo-section-head" }, [v("h2", null, statusFilter.value === "all" ? "最近运行" : FILTERS.find((item) => item.value === statusFilter.value)?.label ?? "运行"), v("span", null, `${runs.value.items.length} 次运行${refreshing.value ? " · 刷新中" : ""}`)]),
          rows.length > 0 ? v("div", { class: "evo-card", role: "list" }, [v("div", { class: "evo-list-head" }, ["运行", "状态", "策略", "候选", "更新时间", ""].map((label, i) => v("span", { key: i }, label))), ...rows]) : v("div", { class: "evo-card evo-empty" }, [v("strong", null, statusFilter.value === "all" ? "还没有自进化运行" : "此状态下没有运行"), statusFilter.value === "all" ? "从一次真实执行创建运行；不会读取最新或可变分支。" : "切换左侧筛选查看其他运行。"]),
          v("p", { class: "evo-note" }, "长期运行会保留不可变的证据、候选与人工决策。请在运行详情确认阶段与外部效果。"),
        ]),
      ];
    }

    function field(label: string, required: boolean, control: VNode, errorValue?: string, help?: string, full = false): VNode {
      return v("label", { class: `evo-field${full ? " full" : ""}` }, [
        v("span", { class: "evo-label" }, [label, required ? v("span", { class: "evo-required", "aria-hidden": "true" }, "*") : null]),
        control, ...(errorValue ? [v("span", { class: "evo-error", role: "alert" }, errorValue)] : []), ...(help ? [v("span", { class: "evo-help" }, help)] : []),
      ]);
    }
    function textInput(fieldName: keyof typeof form, placeholder: string, extra: Record<string, unknown> = {}, errorValue?: string): VNode {
      return v("input", { ...extra, class: `evo-input${errorValue ? " invalid" : ""}`.trim(), type: extra.type ?? "text", value: form[fieldName], placeholder, "aria-invalid": errorValue ? "true" : undefined, onInput: (event: Event) => { const target = event.target as HTMLInputElement; form[fieldName] = target.value; onFormInput(); } });
    }
    function policyDescription(policy: EvolutionPolicy): string {
      if (policy.generator === "deterministic") return "直接由确定性生成器提出候选，不调用受管模型。";
      return "由受管模型生成建议；仍需通过独立质检、人工批准与人工发布。";
    }
    function renderNew(): Child[] {
      const show = submitAttempted.value;
      return [
        v("button", { class: "evo-back", type: "button", onClick: () => go("#/runs") }, [ChevronIcon({ direction: "left" }), "全部运行"]),
        v("div", { class: "evo-kicker" }, [EvolutionIcon({ size: 15 }), "自进化 · 新建运行"]),
        v("div", { class: "evo-hero" }, v("div", null, [v("h1", null, "固定证据，生成可人工审阅的候选。"), v("p", null, "选择已发布的内置策略，并指定不可变执行证据。提交只入队，不生成、不批准、不发布，也不承诺一定产生候选。")])),
        error.value ? noticeBox(error.value) : null,
        v("form", { class: "evo-form", novalidate: true, onSubmit: (event: Event) => { event.preventDefault(); void submitRun(); } }, [
          v("section", { class: "evo-panel" }, [
            v("h3", null, "1　固定证据来源"), v("p", { class: "evo-small evo-muted", style: { margin: "0 0 .8rem" } }, "来源必须是已提交、已结束的固定执行代与截止 Turn；不跟随后续新消息。"),
            v("div", { class: "evo-field-grid" }, [
              field("项目 ID", true, textInput("project_id", "例如 project-abc", { autocomplete: "off", spellcheck: false }, show ? sourceErrors.value.project_id : undefined), show ? sourceErrors.value.project_id : undefined),
              field("Agent ID", true, textInput("agent_id", "例如 reply-assistant", { autocomplete: "off", spellcheck: false }, show ? sourceErrors.value.agent_id : undefined), show ? sourceErrors.value.agent_id : undefined),
              field("分支 ID", true, textInput("branch_id", "例如 main", { autocomplete: "off", spellcheck: false }, show ? sourceErrors.value.branch_id : undefined), show ? sourceErrors.value.branch_id : undefined),
              field("执行代", true, textInput("execution_generation", "≥ 1 的整数", { type: "number", min: "1", step: "1", inputmode: "numeric" }, show ? sourceErrors.value.execution_generation : undefined), show ? sourceErrors.value.execution_generation : undefined, "固定为产生该证据的那一代，不接受 latest。"),
              field("截止 Turn ID", true, textInput("through_turn_id", "例如 turn-000123", { autocomplete: "off", spellcheck: false }, show ? sourceErrors.value.through_turn_id : undefined), show ? sourceErrors.value.through_turn_id : undefined, undefined, true),
            ]),
          ]),
          v("section", { class: "evo-panel" }, [
            v("h3", null, "2　固定改进目标"), v("p", { class: "evo-small evo-muted", style: { margin: "0 0 .8rem" } }, "目标是已发布的 Ability 版本及其中一份 Skill。候选只写入模块自己的暂存区，不直接改正式版本。"),
            v("div", { class: "evo-field-grid" }, [
              field("Ability 版本 ID", true, textInput("target_id", "例如 ver_…", { autocomplete: "off", spellcheck: false }, show ? targetErrors.value.id : undefined), show ? targetErrors.value.id : undefined),
              field("Skill 成员", true, textInput("member", "skills/<name>/SKILL.md", { autocomplete: "off", spellcheck: false, pattern: "skills/[a-z0-9]+(?:-[a-z0-9]+)*/SKILL\\.md" }, show ? targetErrors.value.member : undefined), show ? targetErrors.value.member : undefined, "只允许单个小写 kebab-case Skill 文本。"),
              field("完整基线摘要", true, textInput("digest", "sha256:<64 位小写十六进制>", { autocomplete: "off", spellcheck: false }, show ? targetErrors.value.digest : undefined), show ? targetErrors.value.digest : undefined, "提交时核对，摘要不一致会拒绝创建，不改读最新版本。", true),
            ]),
          ]),
          v("section", { class: "evo-panel" }, [
            v("h3", null, "3　选择版本化策略"), v("p", { class: "evo-small evo-muted", style: { margin: "0 0 .8rem" } }, "策略只能从已启用的内置版本选择，不接受浏览器自由提示词。"),
            loading.value && allPolicies.value.length === 0 ? v("div", { class: "evo-muted evo-small" }, "正在读取策略目录…") : allPolicies.value.length === 0 ? v("div", { class: "evo-empty" }, [v("strong", null, "暂无可用的自进化策略"), "服务尚未提供已启用策略；没有策略时不能创建运行。"]) : v("div", { class: "evo-policy-options", role: "radiogroup", "aria-label": "策略" }, allPolicies.value.map((policy) =>
              v("label", { class: `evo-policy-option${form.policyId === policy.id ? " is-selected" : ""}` }, [
                v("input", { type: "radio", name: "evolution-policy", value: policy.id, checked: form.policyId === policy.id, onChange: () => pickPolicy(policy.id) }),
                v("strong", null, `${policy.id} · v${policy.version}`),
                v("p", null, policyDescription(policy)),
                v("div", { class: "evo-tags" }, [v("span", { class: "evo-tag" }, `生成器 ${generationLabel(policy.generator)}`), v("span", { class: "evo-tag" }, `最多 ${policy.max_candidates} 个候选`), v("span", { class: "evo-tag" }, `质检策略 ${policy.quality_policy_id}`), v("span", { class: "evo-tag evo-mono" }, shortId(policy.policy_digest, 28))]),
              ]))),
            show && !form.policyId ? v("span", { class: "evo-error", role: "alert" }, "请选择一个已启用的策略。") : null,
          ]),
          v("div", { class: "evo-form-actions" }, [
            button("取消", () => go("#/runs"), { ghost: true }),
            submitAttempted.value && !formValid.value ? v("span", { class: "evo-error", style: { alignSelf: "center" } }, "请修正标出的字段后再提交。") : null,
            button(loading.value ? "正在提交…" : "提交运行", () => { submitAttempted.value = true; void submitRun(); }, { primary: true, type: "submit", disabled: loading.value }),
          ]),
        ]),
      ];
    }
    function renderUnit(unit: ExperienceUnit, index: number): VNode {
      const payload = unit.payload ? JSON.stringify(unit.payload) : "";
      return v("div", { class: "evo-unit" }, [
        v("span", { class: "evo-seq" }, `#${index + 1}`),
        v("div", { style: { minWidth: "0" } }, [
          v("div", null, [v("strong", null, unit.kind), unit.target_member ? v("span", { class: "evo-muted evo-small" }, ` · ${unit.target_member}`) : null]),
          v("div", { style: { marginTop: ".2rem" } }, unit.evidence_seqs.map((seq) => v("span", { class: "evo-seq", style: { marginRight: ".25rem" } }, `证据 #${seq}`))),
          payload ? v("div", { class: "evo-mono evo-muted", style: { marginTop: ".25rem", whiteSpace: "pre-wrap", overflowWrap: "anywhere" } }, payload.length > 420 ? `${payload.slice(0, 420)}…` : payload) : null,
        ]),
      ]);
    }
    function evidenceCard(evidence: EvidenceSummary | null): VNode {
      if (!evidence) return v("section", { class: "evo-panel" }, [v("h3", null, "经验证据"), v("p", { class: "evo-small evo-muted", style: { margin: 0 } }, "证据提取尚未完成。")]);
      return v("section", { class: "evo-panel" }, [
        v("div", { class: "evo-section-head", style: { marginBottom: ".45rem" } }, [v("h3", { style: { margin: 0 } }, "经验证据"), pill(EVIDENCE_LABELS[evidence.status] ?? evidence.status, ["final", "complete"].includes(evidence.status) ? "green" : evidence.status === "failed" ? "red" : "blue")]),
        v("div", { class: "evo-grid3" }, [
          v("div", { class: "evo-metric" }, [v("small", null, "纳入证据单元"), v("strong", null, `${evidence.item_count} 项`) ]),
          v("div", { class: "evo-metric" }, [v("small", null, "脱敏 / 省略"), v("strong", null, `${evidence.redactions} 处脱敏 · ${evidence.omitted_count} 项省略`)]),
          v("div", { class: "evo-metric" }, [v("small", null, "证据摘要"), v("code", null, shortId(evidence.digest, 34))]),
        ]),
        evidence.modeled_seqs.length > 0 ? v("p", { class: "evo-small evo-muted", style: { margin: ".1rem 0 .5rem" } }, `参与受管提取的证据序号：${evidence.modeled_seqs.join("、")}`) : null,
        v("div", { class: "evo-muted evo-small", style: { marginTop: ".3rem" } }, "证据是固定来源的截取与脱敏结果；原始会话仍归各自权威模块所有。"),
      ]);
    }
    function renderRun(): Child[] {
      const view = run.value;
      if (loading.value && !view) return [v("div", { class: "evo-empty" }, "正在读取运行详情…"), error.value ? noticeBox(error.value) : null];
      if (!view) return [v("button", { class: "evo-back", type: "button", onClick: () => go("#/runs") }, [ChevronIcon({ direction: "left" }), "全部运行"]), error.value ? noticeBox(error.value) : v("div", { class: "evo-empty" }, [v("strong", null, "未找到这次运行"), "它可能已被清理，或资源登记尚未包含该模块。"]), ...(error.value ? [button("重试", () => { void load(); }, { small: true })] : [])];
      const status = runStatus(view.status); const stage = runStage(view.stage); const currentStep = stageStep(view.stage, view.status);
      const rows = view.candidates.map((item) => {
        const state = candidateState(item.stage);
        return v("button", { class: "evo-entry-row", type: "button", onClick: () => openCandidate(item), "aria-label": `查看候选 ${item.headline || item.candidate_id}` }, [
          v("div", { class: "evo-row-title" }, [v("span", { class: "evo-row-icon", "aria-hidden": "true" }, [EvolutionIcon({ size: 17 })]), v("div", { style: { minWidth: "0" } }, [v("strong", null, item.headline || `候选 #${item.ordinal}`), v("small", null, `${generationLabel(item.generator)} · 第 ${item.ordinal} 项 · ${shortId(item.candidate_id, 22)}`)] )]),
          v("div", { class: "evo-cell" }, statusPill(state.label, state.tone)),
          v("div", { class: "evo-cell" }, v("span", { class: "evo-policy-cell" }, generationLabel(item.generator))),
          v("div", { class: "evo-cell" }, item.eligible ? "放行" : "待定"),
          v("div", { class: "evo-cell" }, `修订 ${item.revision}`),
          v("span", { class: "evo-chevron" }, [ChevronIcon()]),
        ]);
      });
      const steps = [["固定执行证据", `${view.evidence?.item_count ?? 0} 条纳入`], ["提取与生成", generationLabel(view.generation.used ?? view.generation.requested ?? "—")], ["独立质检与门禁", "由外部策略判定"], ["人工决定与发布", "默认不自动上线"]];
      return [
        v("button", { class: "evo-back", type: "button", onClick: () => go("#/runs") }, [ChevronIcon({ direction: "left" }), "全部运行"]),
        v("div", { class: "evo-detail-head" }, [
          v("div", null, [renderKicker("自进化 · 运行详情"), v("h1", null, view.target.member || view.target.id || "运行详情"), v("div", { class: "evo-meta" }, [v("span", null, statusPill(status.label, status.tone)), v("span", { class: "evo-mono" }, view.run_id), v("span", null, `修订 ${view.revision}`), v("span", null, `更新 ${dateLabel(view.updated_at)}`), refreshing.value ? v("span", null, "同步中…") : null])]),
          isCancellable.value ? button("取消运行", openCancel, { danger: true, key: "cancel-run" }) : null,
        ]),
        error.value ? noticeBox(error.value, view ? "info" : "") : null,
        notice.value ? v("div", { class: "evo-alert info", role: "status" }, notice.value) : null,
        cancelOpen.value ? v("div", { class: "evo-confirm" }, [v("p", null, "确认取消这次运行？引擎可能正在执行一个不可中断的步骤；取消不会回滚已发生的外部效果。"), v("div", { class: "evo-confirm-actions" }, [button("暂不取消", () => { if (!actionBusy.value) { cancelOpen.value = false; } }, { ghost: true, small: true }), button(actionBusy.value ? "提交中…" : "确认取消", () => { void confirmCancel(); }, { danger: true, small: true, disabled: actionBusy.value, key: "confirm-cancel" })])]) : null,
        actionError.value && cancelOpen.value ? noticeBox(actionError.value) : null,
        view.error ? noticeBox(`${view.error.message || "运行失败"}${view.error.code ? `（${view.error.code}）` : ""}${view.error.retryable ? " · 可重试" : ""}`) : null,
        v("div", { class: "evo-pipeline", "aria-label": "运行阶段" }, steps.map(([title, detail], index) => v("div", { class: "evo-step" }, [v("span", { class: "evo-step-num", "aria-label": index === currentStep ? "当前阶段" : undefined }, index < currentStep ? "✓" : String(index + 1)), v("div", null, [v("strong", null, title), v("small", null, index === currentStep ? stage.label : detail)])]))),
        view.cancel_requested ? v("div", { class: "evo-alert info", role: "status" }, "已请求取消；在收到终态之前，运行仍可能继续推进。") : null,
        v("section", { style: { marginBottom: "1rem" } }, [
          v("div", { class: "evo-section-head" }, [v("h2", null, "改进候选"), v("span", null, `${view.candidates.length} 项 · 只有独立质检与人工批准都满足才能发布`)]),
          rows.length > 0 ? v("div", { class: "evo-card" }, rows) : v("div", { class: "evo-card evo-empty" }, [v("strong", null, isActiveStatus(view.status) ? "候选尚未产生" : "本次运行没有产生候选"), isActiveStatus(view.status) ? "证据提取或受管生成仍在进行；页面会自动刷新状态。" : view.error_codes.length > 0 ? `原因代码：${view.error_codes.join("、")}` : "未产生可展示的候选，这不等于原目标存在问题。"]),
        ]),
        v("div", { class: "evo-grid3" }, [
          v("div", { class: "evo-metric" }, [v("small", null, "固定来源"), v("code", null, `${view.source.project_id} / ${view.source.agent_id}`), v("div", { class: "evo-muted evo-small", style: { marginTop: ".25rem" } }, `分支 ${view.source.branch_id} · 第 ${view.source.execution_generation} 代 · 截至 ${view.source.through_turn_id}`)]),
          v("div", { class: "evo-metric" }, [v("small", null, "目标 Ability 版本"), v("code", null, shortId(view.target.id, 32)), v("div", { class: "evo-muted evo-small", style: { marginTop: ".25rem" } }, shortId(view.target.digest, 44))]),
          v("div", { class: "evo-metric" }, [v("small", null, "版本化策略"), v("code", null, `${shortId(view.policy.id, 24)} · v${view.policy.version}`), v("div", { class: "evo-muted evo-small", style: { marginTop: ".25rem" } }, `模型 ${view.generation.used || "未调用"}${view.generation.degraded_reason ? ` · 降级：${view.generation.degraded_reason}` : ""}`)]),
        ]),
        evidenceCard(view.evidence),
        view.units.length > 0 ? v("section", { class: "evo-panel" }, [v("h3", null, "提取的经验单元"), ...view.units.map(renderUnit)]) : null,
        view.error_codes.length > 0 ? v("p", { class: "evo-note" }, `运行记录的错误代码：${view.error_codes.join("、")}`) : null,
      ];
    }

    function renderGate(view: CandidateView): VNode {
      const gate = view.gate;
      if (!gate) return v("section", { class: "evo-panel", id: "evo-gate" }, [v("div", { class: "evo-section-head" }, [v("h3", { style: { margin: 0 } }, "准入校验"), pill("尚未评估", "neutral")]), v("p", { class: "evo-small evo-muted", style: { margin: 0 } }, "新质检报告到达且当前有效后，系统会重新计算准入校验；在此之前不能批准或发布。")]);
      const checkMark = (status: string): string => status === "passed" || status === "pass" || status === "ok" ? "passed" : status === "failed" || status === "fail" || status === "blocked" ? "failed" : "idle";
      return v("section", { class: "evo-panel", id: "evo-gate" }, [
        v("div", { class: "evo-section-head", style: { justifyContent: "space-between" } }, [v("div", { class: "evo-section-head", style: { margin: 0 } }, [v("h3", { style: { margin: 0 } }, "准入校验"), pill(gate.eligible ? "通过 · 可进入人工决策" : "未通过 · 不可发布", gate.eligible ? "green" : "amber")]), v("span", { class: "evo-mono evo-muted" }, shortId(gate.digest, 28))]),
        v("p", { class: "evo-small evo-muted", style: { margin: "0 0 .5rem" } }, `判定行为：${gate.behavior || "not_run"} · 人工批准${gate.human_approval_required ? "必需" : "未要求"} · 自动发布${gate.automatic_publication_allowed ? "被标记为允许（界面仍不提供自动发布）" : "禁止"}`),
        gate.reasons.length > 0 ? v("div", { class: "evo-alert", style: { marginBottom: ".6rem" } }, `未满足：${gate.reasons.join("、")}`) : null,
        ...gate.checks.map((check) => { const mark = checkMark(check.status); return v("div", { class: "evo-check" }, [v("span", { class: `evo-check-mark ${mark === "failed" ? "bad" : mark === "idle" ? "idle" : ""}`.trim(), "aria-hidden": "true" }, mark === "passed" ? "✓" : mark === "failed" ? "×" : "·"), v("div", { style: { minWidth: "0" } }, [v("strong", null, `${check.code} · ${check.status}`), check.reason_code ? v("span", { class: "evo-mono evo-muted" }, ` (${check.reason_code})`) : null, check.detail ? v("div", { class: "evo-small evo-muted", style: { overflowWrap: "anywhere" } }, check.detail) : null])]); }),
        v("p", { class: "evo-note", style: { marginLeft: 0 } }, "准入校验摘要绑定当前候选修订与有效报告；报告到期、候选被重评或修订变化后，旧的批准不再适用。"),
      ]);
    }
    function renderAssessment(view: CandidateView): VNode {
      const assessment = view.assessment;
      return v("section", { class: "evo-panel", id: "evo-assessment" }, [
        v("div", { class: "evo-section-head", style: { marginBottom: ".45rem" } }, [v("h3", { style: { margin: 0 } }, "独立质检"), assessment ? pill(assessmentLabel(assessment.status), assessmentTone(assessment.status)) : pill("尚未送检", "neutral")]),
        assessment ? v("div", null, [
          v("div", { class: "evo-grid3" }, [
            v("div", { class: "evo-metric" }, [v("small", null, "判定"), v("strong", null, assessment.verdict ? ({ pass: "通过", reject: "拒绝", inconclusive: "无结论" } as Record<string, string>)[assessment.verdict] ?? "状态未知" : "等待报告")]),
            v("div", { class: "evo-metric" }, [v("small", null, "质检策略"), v("code", null, assessment.policy_id || "—")]),
            v("div", { class: "evo-metric" }, [v("small", null, "报告有效性"), v("strong", null, assessment.fresh ? `当前有效 · 至 ${dateLabel(assessment.expires_at ?? "")}` : assessment.expires_at ? `不再有效 · 曾至 ${dateLabel(assessment.expires_at)}` : "报告尚未到达")]),
          ]),
          v("div", { class: "evo-meta", style: { marginTop: 0 } }, [v("span", null, `检查 ${shortId(assessment.inspection_id, 26)}`), v("span", null, `报告 ${shortId(assessment.report_id, 26)}`), assessment.report_digest ? v("span", { class: "evo-mono" }, shortId(assessment.report_digest, 34)) : null]),
          v("p", { class: "evo-small evo-muted", style: { margin: ".6rem 0 0" } }, "质检由独立模块执行；此页面只引用模块给出的检查、报告和判定，不调用其内部接口，也不把“通过”解释为发布许可。"),
        ]) : v("p", { class: "evo-small evo-muted", style: { margin: 0 } }, "候选尚未提交给独立质检。没有当前有效的质检报告时，准入校验不会通过，也不能人工批准或发布。"),
      ]);
    }
    function renderCandidate(): Child[] {
      const view = candidate.value;
      if (loading.value && !view) return [v("div", { class: "evo-empty" }, "正在读取候选详情…"), error.value ? noticeBox(error.value) : null];
      if (!view) return [v("button", { class: "evo-back", type: "button", onClick: () => go("#/runs") }, [ChevronIcon({ direction: "left" }), "全部运行"]), error.value ? noticeBox(error.value) : v("div", { class: "evo-empty" }, [v("strong", null, "未找到这个候选"), "它可能已被清理，或所属运行尚未同步。"]), error.value ? button("重试", () => { void load(); }, { small: true }) : null];
      const shownState = displayState(view); const state = candidateState(shownState); const execution = executionState(view); const gate = view.gate; const review = view.review; const pub = view.publication;
      const canReassess = execution === "staged" && !["submitting", "pending"].includes(view.assessment?.status ?? "") && !["queued", "sending"].includes(pub.status);
      const canDecide = shownState === "awaiting_review" && gate?.eligible === true && !!gate.digest && review === null && !isCandidatePending(view);
      const canPublish = review?.decision === "approved" && gate?.eligible === true && review.gate_digest === gate?.digest && ["not_requested", "failed"].includes(pub.status);
      const staleReview = review?.decision === "approved" && gate && review.gate_digest !== gate.digest;
      const publicationLabel = (value: string): { label: string; tone: string } => ({ not_requested: { label: "尚未请求发布", tone: "neutral" }, queued: { label: "发布已入队", tone: "blue" }, sending: { label: "正在提交提升", tone: "blue" }, published: { label: "已发布", tone: "green" }, failed: { label: "发布失败", tone: "red" } } as Record<string, { label: string; tone: string }>)[value] ?? { label: "状态未知", tone: "neutral" };
      const pubLabel = publicationLabel(pub.status);
      const backRun = () => go(`#/runs/${encodeURIComponent(view.run_id)}`);
      const actionTitle = pendingAction.value === "approve" ? "确认人工批准" : pendingAction.value === "reject" ? "确认人工拒绝" : pendingAction.value === "publish" ? "确认人工发布" : pendingAction.value === "reassess" ? "确认重新质检" : "";
      return [
        v("button", { class: "evo-back", type: "button", onClick: backRun, disabled: !view.run_id }, [ChevronIcon({ direction: "left" }), "返回运行详情"]),
        v("div", { class: "evo-detail-head" }, [
          v("div", { style: { minWidth: "0" } }, [renderKicker(`自进化 · 候选详情 · 第 ${view.ordinal} 项`), v("h1", null, candidateLabel.value || `候选 ${shortId(view.candidate_id, 22)}`), v("div", { class: "evo-meta" }, [v("span", null, statusPill(state.label, state.tone)), v("span", { class: "evo-mono" }, view.candidate_id), v("span", null, `修订 ${view.revision}`), v("span", null, `生成器 ${generationLabel(view.generator)}`), refreshing.value ? v("span", null, "同步中…") : null])]),
          v("div", { style: { display: "flex", gap: ".5rem", flexWrap: "wrap" } }, [canReassess ? button("重新质检", () => prepareAction("reassess"), { small: true, disabled: actionBusy.value || loading.value, key: "reassess" }) : null]),
        ]),
        error.value ? noticeBox(error.value, view ? "info" : "") : null,
        notice.value ? v("div", { class: "evo-alert info", role: "status" }, notice.value) : null,
        view.stage.invalid_reason || view.stage.error_code ? noticeBox(`候选校验未通过：${view.stage.error_code || "CANDIDATE_INVALID"}${view.stage.invalid_reason ? ` · ${view.stage.invalid_reason}` : ""}`) : null,
        execution === "staging" ? v("div", { class: "evo-alert info", role: "status" }, "正在把候选写入模块暂存区；暂存成功不等于质检或发布成功。") : null,
        v("div", { class: "evo-grid3" }, [
          v("div", { class: "evo-metric" }, [v("small", null, "目标成员"), v("code", null, view.target_member || "—")]),
          v("div", { class: "evo-metric" }, [v("small", null, "固定基线版本"), v("code", null, shortId(view.baseline.ability_version_id, 30)), v("div", { class: "evo-muted evo-small" }, shortId(view.baseline.digest, 38))]),
          v("div", { class: "evo-metric" }, [v("small", null, "发布状态"), v("div", null, statusPill(pubLabel.label, pubLabel.tone)), pub.version ? v("div", { class: "evo-mono", style: { marginTop: ".3rem" } }, typeof pub.version === "string" ? pub.version : JSON.stringify(pub.version)) : null]),
        ]),
        v("section", { class: "evo-panel" }, [
          v("h3", null, "诊断与证据"), v("p", { style: { margin: ".35rem 0 .55rem", fontSize: ".83rem", whiteSpace: "pre-wrap", overflowWrap: "anywhere" } }, view.diagnosis || "没有可展示的诊断。"),
          view.evidence_seqs.length > 0 ? v("div", { class: "evo-tags" }, view.evidence_seqs.map((seq) => v("span", { class: "evo-seq" }, `证据 #${seq}`))) : null,
          ...view.diagnosis_evidence.map((item) => v("div", { class: "evo-unit" }, [v("span", { class: "evo-seq" }, `#${item.seq}`), v("div", { style: { minWidth: "0" } }, [v("div", { class: "evo-small evo-muted" }, `${item.kind}${item.role ? ` · ${item.role}` : ""}`), item.text ? v("div", { style: { whiteSpace: "pre-wrap", overflowWrap: "anywhere", marginTop: ".15rem" } }, item.text) : null])])),
        ]),
        v("section", { class: "evo-panel", id: "evo-diff" }, [
          v("div", { class: "evo-section-head", style: { marginBottom: ".35rem" } }, [v("h3", { style: { margin: 0 } }, "候选差异"), view.diff ? pill(view.diff.format, "neutral") : pill("暂无差异文本", "neutral")]),
          view.diff ? v("div", null, [v("div", { class: "evo-meta", style: { marginTop: 0, marginBottom: ".35rem" } }, [v("span", { class: "evo-mono" }, `原 ${shortId(view.diff.base_sha256, 26)}`), v("span", { class: "evo-mono" }, `新 ${shortId(view.diff.new_sha256, 26)}`)]), v("pre", { class: "evo-code", tabindex: "0", "aria-label": "候选差异文本" }, view.diff.text)]) : v("p", { class: "evo-small evo-muted", style: { margin: 0 } }, execution === "invalid" ? "候选未通过暂存校验，不会形成可发布的差异。" : "暂存完成后才有经过服务端核对的差异。"),
          view.stage.changed_paths.length > 0 ? v("p", { class: "evo-small evo-muted", style: { margin: ".5rem 0 0" } }, `涉及成员：${view.stage.changed_paths.join("、")}`) : null,
          v("p", { class: "evo-note", style: { marginLeft: 0 } }, "预览来自模块自己的不可变候选。当前仅为文本差异，不会自动应用、覆盖或执行任何内容。"),
        ]),
        renderAssessment(view),
        renderGate(view),
        v("section", { class: "evo-panel", id: "evo-publication" }, [
          v("div", { class: "evo-section-head", style: { marginBottom: ".4rem" } }, [v("h3", { style: { margin: 0 } }, "人工决策与发布"), pill(pubLabel.label, pubLabel.tone)]),
          review ? v("div", null, [v("div", { style: { fontSize: ".83rem" } }, `${review.decision === "approved" ? "已人工批准" : "已人工拒绝"} · ${review.reviewer || "审阅者"} · ${dateLabel(review.created_at)}`), v("div", { class: "evo-meta" }, [v("span", { class: "evo-mono" }, `批准记录 ${review.id}`), v("span", { class: "evo-mono" }, `门禁摘要 ${shortId(review.gate_digest, 34)}`)]), review.note ? v("p", { style: { margin: ".4rem 0 0", fontSize: ".8rem", whiteSpace: "pre-wrap" } }, review.note) : null]) : v("p", { class: "evo-small evo-muted", style: { margin: 0 } }, "尚无人工作出批准或拒绝决定。只有当前有效质检与通过的门禁校验同时满足时，人工决策按钮才可用。"),
          staleReview ? noticeBox("当前门禁摘要已与被批准的摘要不同；之前的批准不能用于发布，请重新审阅并决定。") : null,
          pub.status === "failed" && pub.error ? noticeBox(`${pub.error.message || "发布提升失败"}${pub.error.code ? `（${pub.error.code}）` : ""}`) : null,
          pub.status === "published" ? v("p", { class: "evo-small", style: { margin: ".65rem 0 0", color: "#8ddabb" } }, "提升已得到确认。是否生效以权威版本记录为准；其他页面可能需要刷新。") : null,
          canDecide || canPublish ? v("div", { style: { display: "flex", flexWrap: "wrap", gap: ".5rem", marginTop: ".85rem" } }, [
            canDecide ? button("人工批准", () => prepareAction("approve"), { primary: true, small: true, disabled: actionBusy.value, key: "approve" }) : null,
            canDecide ? button("人工拒绝", () => prepareAction("reject"), { danger: true, small: true, disabled: actionBusy.value, key: "reject" }) : null,
            canPublish ? button(actionBusy.value && pendingAction.value === "publish" ? "提交中…" : "人工发布", () => prepareAction("publish"), { primary: true, small: true, disabled: actionBusy.value, key: "publish" }) : null,
          ]) : null,
          pendingAction.value !== "" && pendingAction.value !== "reassess" ? v("div", { class: "evo-confirm", role: "region", "aria-label": actionTitle }, [
            v("div", { style: { flex: "1 1 16rem", minWidth: "0" } }, [
              v("p", null, actionTitle),
              v("div", { class: "evo-small evo-muted", style: { marginBottom: ".4rem" } }, pendingAction.value === "approve" ? "批准将绑定当前候选修订与门禁摘要；不会自动发布，稍后仍需单独人工发起。" : pendingAction.value === "publish" ? "发布将把当前已批准候选交给受管提升流程；入队不代表成功，也不能自动回滚。" : "拒绝只作用于当前候选，不会修改原 Ability 版本。请填写拒绝原因。"),
              pendingAction.value === "publish" ? (() => { let gateDigest = ""; return v("div", { class: "evo-mono evo-muted", "data-gate-digest": gateDigest }); })() : null,
              pendingAction.value !== "publish" ? v("textarea", { class: `evo-input evo-textarea${actionError.value && pendingAction.value === "reject" ? " invalid" : ""}`.trim(), placeholder: pendingAction.value === "reject" ? "拒绝原因（必填，最多 500 字）" : "备注（可选，最多 500 字）", maxlength: 500, value: actionNote.value, onInput: (event: Event) => { actionNote.value = (event.target as HTMLTextAreaElement).value; noteChanged(); } }) : null,
            ]),
            v("div", { class: "evo-confirm-actions" }, [button("取消", closeAction, { ghost: true, small: true, disabled: actionBusy.value }), button(actionBusy.value ? "处理中…" : pendingAction.value === "approve" ? "确认批准" : pendingAction.value === "reject" ? "确认拒绝" : "确认发布", () => { void executeAction(); }, { primary: pendingAction.value === "approve" || pendingAction.value === "publish", danger: pendingAction.value === "reject", small: true, disabled: actionBusy.value, key: "confirm-action" })]),
          ]) : null,
          actionError.value && pendingAction.value !== "" ? v("div", { style: { marginTop: ".55rem" } }, noticeBox(actionError.value)) : null,
        ]),
        view.assessments_history.length > 0 ? v("section", { class: "evo-panel" }, [v("h3", null, "质检评估历史"), ...view.assessments_history.map((item) => v("div", { class: "evo-unit" }, [v("span", { class: "evo-seq" }, shortId(item.id, 16)), v("div", null, `${assessmentLabel(item.status)}${item.verdict ? ` · ${({ pass: "通过", reject: "拒绝", inconclusive: "无结论" } as Record<string, string>)[item.verdict] ?? "状态未知"}` : ""}${item.error_code ? ` · ${item.error_code}` : ""}`)]))]) : null,
      ];
    }

    const onWindowHash = (): void => onHashChange();
    onMounted(() => { window.addEventListener("hashchange", onWindowHash); void load(); });
    onBeforeUnmount(() => { disposed = true; clearTimer(); requestController?.abort(); window.removeEventListener("hashchange", onWindowHash); });

    return () => {
      let main: Child | Child[];
      if (route.value.name === "new") main = renderNew();
      else if (route.value.name === "run") main = renderRun();
      else if (route.value.name === "candidate") main = renderCandidate();
      else main = renderRuns();
      return v("div", { class: "evo-view" }, [renderSide(), v("main", { class: "evo-main", tabindex: "-1" }, v("div", { class: "evo-content" }, Array.isArray(main) ? main : [main]))]);
    };
  },
});

export const EvolutionView = View;
