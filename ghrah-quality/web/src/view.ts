import {
  computed,
  defineComponent,
  h,
  onBeforeUnmount,
  onMounted,
  ref,
  type PropType,
  type VNode,
} from "vue";
import type { ObserverHost } from "@ghrah/observer-web/host";
import { createQualityApi, newIdempotencyKey, qualityErrorMessage, isAbortError, type QualitySubjectInput } from "./api.ts";
import {
  advisorLabel,
  advisorTone,
  formatDateTime,
  formatDuration,
  formatListTime,
  isActiveStatus,
  parseQualityHash,
  policyModeLabel,
  qualityHash,
  shortToken,
  stageLabel,
  statusLabel,
  statusTone,
  subjectKindLabel,
  verdictLabel,
  verdictTone,
  type NewInspectionPrefill,
  type QualityScreen,
  type Tone,
} from "./format.ts";
import { icon } from "./icons.ts";
import type { InspectionSummary, InspectionView, QualityPolicy } from "./model.ts";
import { renderReport } from "./report.ts";
import { installQualityStyles } from "./styles.ts";

type LoadState = "idle" | "loading" | "ready" | "error";

const POLL_INTERVAL_MS = 1200;
const DIGEST_PATTERN = /^sha256:[0-9a-f]{64}$/;

const SIDEBAR_FILTERS: readonly { readonly value: string; readonly label: string; readonly tone: Tone }[] = [
  { value: "all", label: "全部检查", tone: "neutral" },
  { value: "queued", label: "排队中", tone: "neutral" },
  { value: "running", label: "检查中", tone: "info" },
  { value: "succeeded", label: "已完成", tone: "success" },
  { value: "failed", label: "失败", tone: "danger" },
  { value: "cancelled", label: "已取消", tone: "neutral" },
];

const PIPELINE: readonly (readonly [string, string])[] = [
  ["固定快照", "kind · id · sha256 摘要"],
  ["版本化策略", "内置规则，不热改"],
  ["只读检查", "Skill 文本，不执行"],
  ["不可变报告", "三态结论 + 覆盖范围"],
];

const POLICY_COPY: Readonly<Record<string, { readonly title: string; readonly description: string }>> = {
  "structure.v1": {
    title: "结构与引用检查",
    description: "校验 Skill frontmatter、名称、描述、正文与相对引用，不调用模型。适合先做低成本的结构校验。",
  },
  "reviewed_text.v1": {
    title: "结构检查 + 受管文本审阅",
    description: "先运行确定性规则，再交由受管模型给出结构化建议；高严重度意见只转为无结论，不冒充确定性缺陷。",
  },
};

function badge(text: string, tone: Tone = "neutral", extra: Readonly<Record<string, unknown>> = {}): VNode {
  return h("span", { class: "quality-badge", "data-tone": tone, ...extra }, text);
}

function buttonLabel(iconName: string, text: string): VNode[] {
  return [icon(iconName), h("span", text)];
}

function screenSignature(screen: QualityScreen): string {
  if (screen.name === "detail") return `detail:${screen.id}`;
  if (screen.name === "new") {
    const p = screen.prefill;
    return p ? `new:${p.kind}:${p.id}:${p.digest}:${p.policyId}` : "new";
  }
  return "list";
}

/** 质检真实工作区：只通过 host.request 访问模块 API，拥有自己的页面状态与内嵌路由。 */
export const QualityView = defineComponent({
  name: "QualityView",
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
  },
  setup(props) {
    installQualityStyles();
    const api = createQualityApi(props.host);
    const screen = ref<QualityScreen>(typeof location === "undefined" ? { name: "list" } : parseQualityHash(location.hash));
    let currentSignature = "";
    let mounted = true;

    const statusFilter = ref("all");
    const policies = ref<QualityPolicy[]>([]);
    const policiesState = ref<LoadState>("idle");
    const policiesError = ref("");

    const listItems = ref<InspectionSummary[]>([]);
    const listCursor = ref<string | null>(null);
    const listState = ref<LoadState>("idle");
    const listError = ref("");
    const loadingMore = ref(false);
    const loadingMoreError = ref("");
    let listAbort: AbortController | null = null;
    let listSeq = 0;

    const detail = ref<InspectionView | null>(null);
    const detailState = ref<LoadState>("idle");
    const detailError = ref("");
    let detailAbort: AbortController | null = null;
    let detailSeq = 0;
    let pollTimer: ReturnType<typeof setTimeout> | null = null;

    const subjectKind = ref("ability_candidate");
    const subjectId = ref("");
    const digest = ref("");
    const policyId = ref("");
    const formTouched = ref(false);
    const submitKey = ref(newIdempotencyKey());
    const submitBusy = ref(false);
    const submitError = ref("");
    let submitSeq = 0;

    const cancelConfirm = ref(false);
    const cancelBusy = ref(false);
    const cancelError = ref("");
    let cancelKey = newIdempotencyKey();

    const toast = ref<{ readonly message: string; readonly tone: Tone } | null>(null);
    let toastTimer: ReturnType<typeof setTimeout> | null = null;

    const idError = computed(() => formTouched.value && !subjectId.value.trim() ? "请输入不可变对象的 ID。" : "");
    const digestError = computed(() => {
      if (!formTouched.value) return "";
      return DIGEST_PATTERN.test(digest.value.trim()) ? "" : "请输入 sha256: 加 64 位小写十六进制的完整摘要。";
    });
    const policyError = computed(() => {
      if (!formTouched.value) return "";
      if (policiesState.value !== "ready") return "策略目录尚未就绪，请先重试加载。";
      return policies.value.some((policy) => policy.id === policyId.value) ? "" : "请选择一个检查策略。";
    });

    function showToast(message: string, tone: Tone = "info", duration = 3400): void {
      if (!mounted) return;
      if (toastTimer) clearTimeout(toastTimer);
      toast.value = { message, tone };
      toastTimer = setTimeout(() => { if (mounted) toast.value = null; }, duration);
    }

    function clearPoll(): void {
      if (pollTimer) clearTimeout(pollTimer);
      pollTimer = null;
    }

    function schedulePoll(inspectionId: string): void {
      clearPoll();
      if (!mounted || screen.value.name !== "detail" || screen.value.id !== inspectionId) return;
      pollTimer = setTimeout(() => {
        pollTimer = null;
        if (!mounted || screen.value.name !== "detail" || screen.value.id !== inspectionId) return;
        void loadDetail(inspectionId, true);
      }, POLL_INTERVAL_MS);
    }

    async function loadPolicies(): Promise<void> {
      if (policiesState.value === "loading") return;
      policiesState.value = "loading";
      policiesError.value = "";
      try {
        const result = await api.policies();
        if (!mounted) return;
        policies.value = [...result];
        policiesState.value = "ready";
        if (!policies.value.some((policy) => policy.id === policyId.value)) {
          policyId.value = policies.value[0]?.id ?? "";
        }
      } catch (error) {
        if (!mounted) return;
        policiesState.value = "error";
        policiesError.value = qualityErrorMessage(error, "无法读取质检策略目录，请稍后重试");
      }
    }

    async function loadList(reset: boolean): Promise<void> {
      if (!reset && loadingMore.value) return;
      const seq = ++listSeq;
      listAbort?.abort();
      const controller = new AbortController();
      listAbort = controller;
      if (reset) {
        listState.value = "loading";
        listError.value = "";
        loadingMoreError.value = "";
        listItems.value = [];
        listCursor.value = null;
        loadingMore.value = false;
      } else {
        loadingMore.value = true;
        loadingMoreError.value = "";
      }
      try {
        const page = await api.list({
          status: statusFilter.value === "all" ? undefined : statusFilter.value,
          cursor: reset ? null : listCursor.value,
          limit: 30,
        }, controller.signal);
        if (!mounted || seq !== listSeq) return;
        if (reset) {
          listItems.value = [...page.items];
        } else {
          const known = new Set(listItems.value.map((item) => item.id));
          listItems.value = [...listItems.value, ...page.items.filter((item) => !known.has(item.id))];
        }
        listCursor.value = page.next_cursor;
        listState.value = "ready";
        listError.value = "";
      } catch (error) {
        if (!mounted || seq !== listSeq || isAbortError(error)) return;
        if (reset) {
          listState.value = "error";
          listError.value = qualityErrorMessage(error, "无法读取检查列表，请稍后重试");
        } else {
          loadingMoreError.value = qualityErrorMessage(error, "加载更多检查失败，请重试");
        }
      } finally {
        if (mounted && seq === listSeq) loadingMore.value = false;
      }
    }

    async function loadDetail(inspectionId: string, silent: boolean): Promise<void> {
      clearPoll();
      detailAbort?.abort();
      const controller = new AbortController();
      detailAbort = controller;
      const seq = ++detailSeq;
      if (!silent) {
        detailState.value = "loading";
        detailError.value = "";
        detail.value = null;
        cancelConfirm.value = false;
        cancelError.value = "";
      }
      try {
        const view = await api.get(inspectionId, controller.signal);
        if (!mounted || seq !== detailSeq) return;
        const revisionChanged = detail.value?.revision !== view.revision;
        detail.value = view;
        detailState.value = "ready";
        detailError.value = "";
        if (revisionChanged) {
          cancelKey = newIdempotencyKey();
          cancelConfirm.value = false;
        }
        if (isActiveStatus(view.status)) schedulePoll(inspectionId);
      } catch (error) {
        if (!mounted || seq !== detailSeq || isAbortError(error)) return;
        const message = qualityErrorMessage(error, "无法读取检查详情，请稍后重试");
        if (detailState.value === "ready" && detail.value?.inspection_id === inspectionId) {
          detailError.value = message;
          if (isActiveStatus(detail.value.status)) schedulePoll(inspectionId);
        } else {
          detailState.value = "error";
          detailError.value = message;
          detail.value = null;
        }
      }
    }

    function prepareNew(prefill?: NewInspectionPrefill): void {
      subjectKind.value = prefill?.kind === "ability_version" ? "ability_version" : prefill?.kind || "ability_candidate";
      subjectId.value = prefill?.id ?? "";
      digest.value = prefill?.digest ?? "";
      policyId.value = prefill?.policyId || (policies.value[0]?.id ?? policyId.value);
      formTouched.value = false;
      submitError.value = "";
      submitBusy.value = false;
      submitSeq += 1;
      submitKey.value = newIdempotencyKey();
      if (policiesState.value === "idle" || (policiesState.value === "error" && policies.value.length === 0)) void loadPolicies();
    }

    function applyScreen(next: QualityScreen): void {
      screen.value = next;
      currentSignature = screenSignature(next);
      clearPoll();
      listAbort?.abort();
      detailAbort?.abort();
      detailSeq += 1;
      detailError.value = "";
      cancelConfirm.value = false;
      cancelError.value = "";
      submitSeq += 1;
      if (next.name === "new") prepareNew(next.prefill);
      if (next.name === "list") void loadList(true);
      if (next.name === "detail") void loadDetail(next.id, false);
    }

    function navigate(next: QualityScreen): void {
      const target = qualityHash(next);
      if (typeof location !== "undefined" && typeof history !== "undefined") {
        if (`${location.pathname}${location.search}${location.hash}` !== target && location.hash !== target) {
          history.pushState({ quality: next.name }, "", target);
        }
      }
      applyScreen(next);
    }

    function onLocationChange(): void {
      if (!mounted) return;
      const next = typeof location === "undefined" ? { name: "list" } as QualityScreen : parseQualityHash(location.hash);
      if (screenSignature(next) === currentSignature) return;
      applyScreen(next);
    }

    function invalidateSubmission(): void {
      submitKey.value = newIdempotencyKey();
      submitError.value = "";
      cancelConfirm.value = false;
    }

    function selectFilter(status: string): void {
      if (screen.value.name !== "list") {
        statusFilter.value = status;
        navigate({ name: "list" });
        return;
      }
      if (statusFilter.value === status && listState.value === "ready") return;
      statusFilter.value = status;
      void loadList(true);
    }

    async function submitInspection(): Promise<void> {
      if (submitBusy.value) return;
      formTouched.value = true;
      if (idError.value || digestError.value || policyError.value) return;
      const subject: QualitySubjectInput = {
        kind: subjectKind.value,
        id: subjectId.value.trim(),
        digest: digest.value.trim(),
      };
      submitBusy.value = true;
      submitError.value = "";
      const seq = ++submitSeq;
      try {
        const receipt = await api.submit({ idempotencyKey: submitKey.value, subject, policyId: policyId.value });
        if (!mounted || seq !== submitSeq) return;
        if (receipt.created === false) showToast("已返回此前提交的同一次检查，没有重复入队。", "info", 4200);
        if (screen.value.name === "new") navigate({ name: "detail", id: receipt.inspection_id });
        else showToast(`检查已提交：${shortToken(receipt.inspection_id, 12, 4)}`);
      } catch (error) {
        if (mounted && seq === submitSeq) submitError.value = qualityErrorMessage(error, "提交检查失败，请稍后重试");
      } finally {
        if (mounted && seq === submitSeq) submitBusy.value = false;
      }
    }

    function startCancel(): void {
      cancelError.value = "";
      cancelConfirm.value = true;
    }

    async function confirmCancel(): Promise<void> {
      const view = detail.value;
      if (!view || cancelBusy.value || !isActiveStatus(view.status)) return;
      const inspectionId = view.inspection_id;
      cancelBusy.value = true;
      cancelError.value = "";
      try {
        const updated = await api.cancel({ inspectionId, expectedRevision: view.revision, idempotencyKey: cancelKey });
        if (!mounted || screen.value.name !== "detail" || screen.value.id !== inspectionId) return;
        cancelKey = newIdempotencyKey();
        detail.value = updated;
        detailState.value = "ready";
        detailError.value = "";
        cancelConfirm.value = false;
        clearPoll();
        if (isActiveStatus(updated.status)) {
          showToast("已请求取消检查，等待 Worker 完成收尾。");
          schedulePoll(inspectionId);
        } else {
          showToast(updated.status === "cancelled" ? "检查已取消，未生成报告。" : "检查已结束，状态已刷新。");
        }
      } catch (error) {
        if (!mounted || screen.value.name !== "detail" || screen.value.id !== inspectionId) return;
        cancelError.value = qualityErrorMessage(error, "取消检查失败，请刷新状态后重试");
        cancelConfirm.value = false;
        void loadDetail(inspectionId, true);
      } finally {
        if (mounted) cancelBusy.value = false;
      }
    }

    function openDetail(inspectionId: string): void {
      navigate({ name: "detail", id: inspectionId });
    }

    function renderSidebar(): VNode {
      return h("aside", { class: "quality-sidebar", "aria-label": "质检导航" }, [
        h("div", { class: "quality-side-head" }, [
          h("h2", "质检"),
          h("button", {
            type: "button", class: "quality-new-button", disabled: submitBusy.value,
            onClick: () => navigate({ name: "new" }),
          }, buttonLabel("plus", "新建检查")),
        ]),
        h("p", { class: "quality-side-kicker" }, "检查"),
        h("ul", { class: "quality-filters" }, SIDEBAR_FILTERS.map((item) => h("li", { key: item.value }, [
          h("button", {
            type: "button", class: "quality-filter",
            "aria-current": screen.value.name === "list" && statusFilter.value === item.value ? "true" : undefined,
            onClick: () => selectFilter(item.value),
          }, [
            h("span", { class: "quality-filter-mark" }, [h("span", { class: "quality-dot", "data-tone": item.tone })]),
            h("span", item.label),
          ]),
        ]))),
        h("div", { class: "quality-side-foot" }, [
          icon("eye"),
          h("div", {}, [h("strong", "只检查事实"), h("p", "只检查 Skill 文本；不签发发布许可。")]),
        ]),
      ]);
    }

    function renderTopbar(): VNode {
      return h("header", { class: "quality-topbar" }, [
        h("h1", "质检工作台"),
        h("span", { class: "quality-topbar-meta" }, [icon("shield"), "只读检查 · 不签发发布许可"]),
      ]);
    }

    function renderPipeline(): VNode {
      return h("ol", { class: "quality-pipeline", "aria-label": "质检流程" }, PIPELINE.map(([title, detailText], index) =>
        h("li", { key: title }, [
          h("span", { class: "quality-step-number", "data-final": index === PIPELINE.length - 1 ? "true" : undefined }, String(index + 1)),
          h("span", { class: "quality-step-copy" }, [h("strong", title), h("small", detailText)]),
        ])));
    }

    function summaryStatus(item: InspectionSummary): VNode {
      if (item.verdict) {
        const validityNote = item.validity === "expired" ? "已完成 · 已过期" : item.status === "succeeded" ? "已完成 · 有效" : `已完成 · ${statusLabel(item.status)}`;
        return h("div", { class: "quality-status-stack" }, [
          badge(verdictLabel(item.verdict), verdictTone(item.verdict)),
          h("span", { class: "quality-status-note" }, validityNote),
        ]);
      }
      return h("div", { class: "quality-status-stack" }, [
        badge(statusLabel(item.status), statusTone(item.status)),
        item.validity === "expired" && h("span", { class: "quality-status-note" }, "报告已过期"),
      ]);
    }

    function summaryIcon(item: InspectionSummary): string {
      if (item.verdict === "pass") return "check";
      if (item.verdict === "reject") return "cross";
      if (item.verdict === "inconclusive") return "minus";
      return "file";
    }

    function renderList(): VNode {
      const rows = listItems.value.map((item) => {
        const tone = item.verdict ? verdictTone(item.verdict) : statusTone(item.status);
        return h("tr", {
          key: item.id, tabindex: 0, role: "link", style: "cursor: pointer",
          "aria-label": `查看检查 ${item.subject.id}`,
          onClick: () => openDetail(item.id),
          onKeydown: (event: KeyboardEvent) => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              openDetail(item.id);
            }
          },
        }, [
          h("td", {}, [
            h("div", { class: "quality-object-cell" }, [
              h("span", { class: "quality-object-icon", "data-tone": tone }, [icon(summaryIcon(item))]),
              h("span", { class: "quality-object-copy" }, [
                h("span", { class: "quality-object-title", title: item.subject.id }, item.subject.id),
                h("span", { class: "quality-object-meta", title: `${item.subject.kind} · ${item.subject.digest}` }, `${subjectKindLabel(item.subject.kind)} · ${shortToken(item.subject.digest, 18, 5)}`),
              ]),
            ]),
          ]),
          h("td", {}, [summaryStatus(item)]),
          h("td", {}, [badge(item.policy.id, "neutral", { class: "quality-badge quality-policy-tag", title: item.policy.id })]),
          h("td", {}, [
            h("span", { class: "quality-advisor-cell" }, [
              h("span", { class: "quality-dot", "data-tone": advisorTone(item.advisor.status), title: item.advisor.status }),
              advisorLabel(item.advisor.status),
            ]),
          ]),
          h("td", {}, [h("span", { title: formatDateTime(item.created_at) }, formatListTime(item.created_at))]),
          h("td", {}, [h("span", { class: "quality-chevron" }, [icon("chevron")])]),
        ]);
      });

      let body: VNode;
      if (listState.value === "loading" || listState.value === "idle") {
        body = h("div", { class: "quality-state", role: "status" }, [h("span", { class: "quality-spinner", "aria-hidden": "true" }), "正在读取检查记录…"]);
      } else if (listState.value === "error") {
        body = h("div", { class: "quality-empty", role: "alert" }, [
          h("p", listError.value),
          h("button", { type: "button", class: "quality-secondary-button", onClick: () => void loadList(true) }, buttonLabel("refresh", "重新加载")),
        ]);
      } else if (listItems.value.length === 0) {
        body = h("div", { class: "quality-empty" }, [
          h("p", statusFilter.value === "all" ? "还没有检查记录。" : "当前筛选条件下没有检查记录。"),
          statusFilter.value === "all"
            ? h("button", { type: "button", class: "quality-secondary-button", onClick: () => navigate({ name: "new" }) }, buttonLabel("plus", "新建检查"))
            : h("button", { type: "button", class: "quality-secondary-button", onClick: () => selectFilter("all") }, "查看全部检查"),
        ]);
      } else {
        body = h("div", { class: "quality-table-scroll" }, [
          h("table", { class: "quality-table" }, [
            h("thead", {}, [h("tr", {}, [
              h("th", { scope: "col" }, "检查对象"),
              h("th", { scope: "col" }, "结论 / 状态"),
              h("th", { scope: "col" }, "策略"),
              h("th", { scope: "col" }, "顾问"),
              h("th", { scope: "col" }, "创建时间"),
              h("th", { scope: "col" }, [h("span", { class: "quality-visually-hidden" }, "查看详情")]),
            ])]),
            h("tbody", {}, rows),
          ]),
        ]);
      }

      const loadedLabel = listCursor.value ? `已加载前 ${listItems.value.length} 条` : `共 ${listItems.value.length} 条`;
      return h("div", { class: "quality-page" }, [
        h("div", { class: "quality-hero" }, [
          h("div", {}, [
            h("p", { class: "quality-eyebrow" }, [icon("shield"), "质检 · 检查列表"]),
            h("h2", "先看检查结果，再决定是否放行。"),
            h("p", "把一份不可变的 Ability 快照交给版本化策略，得到可复核的发现、三态结论与覆盖范围。质检只提供质量事实，不签发发布许可。"),
          ]),
          h("div", { class: "quality-hero-actions" }, [
            h("button", {
              type: "button", class: "quality-secondary-button", disabled: listState.value === "loading",
              onClick: () => void loadList(true),
            }, buttonLabel("refresh", "刷新")),
            h("button", { type: "button", class: "quality-primary-button", onClick: () => navigate({ name: "new" }) }, buttonLabel("plus", "新建检查")),
          ]),
        ]),
        renderPipeline(),
        h("div", { class: "quality-section-head" }, [h("h3", "最近检查"), h("span", listState.value === "ready" ? loadedLabel : "")]),
        h("div", { class: "quality-card" }, [
          listState.value === "ready" && listItems.value.length > 0
            ? [h("div", { key: "table", class: "quality-list-table" }, [h("div", { class: "quality-table-host" }, [body])]), listCursor.value
              ? h("div", { key: "more", class: "quality-load-more" }, [
                loadingMoreError.value && h("p", { class: "quality-field-error", role: "alert" }, loadingMoreError.value),
                h("button", {
                  type: "button", class: "quality-secondary-button", disabled: loadingMore.value,
                  onClick: () => void loadList(false),
                }, loadingMore.value ? [h("span", { class: "quality-spinner", "aria-hidden": "true" }), h("span", "加载中…")] : buttonLabel("refresh", "加载更多")),
              ]) : null]
            : body,
        ]),
        h("p", { class: "quality-footnote" }, "演示说明：检查不等于发布许可；通过只表示在报告列出的范围内未发现阻断项。"),
      ]);
    }

    function policyDescription(policy: QualityPolicy): { readonly title: string; readonly description: string } {
      return POLICY_COPY[policy.id] ?? { title: "版本化检查策略", description: "由质检策略目录提供的版本化检查规则，具体覆盖范围见所选策略。" };
    }

    function renderNew(): VNode {
      let policyArea: VNode;
      if (policiesState.value === "loading" || policiesState.value === "idle") {
        policyArea = h("div", { class: "quality-state", role: "status" }, [h("span", { class: "quality-spinner", "aria-hidden": "true" }), "正在读取策略目录…"]);
      } else if (policiesState.value === "error") {
        policyArea = h("div", { class: "quality-alert", role: "alert" }, [
          icon("alert"),
          h("div", {}, [h("strong", "策略目录不可用"), h("p", policiesError.value), h("button", { type: "button", class: "quality-secondary-button", onClick: () => void loadPolicies() }, buttonLabel("refresh", "重新加载策略"))]),
        ]);
      } else {
        policyArea = h("div", { class: "quality-policy-grid", role: "radiogroup", "aria-label": "检查策略" }, policies.value.map((policy) => {
          const copy = policyDescription(policy);
          const selected = policyId.value === policy.id;
          return h("label", { key: policy.id, class: "quality-policy-card", "data-selected": selected ? "true" : "false" }, [
            h("input", {
              type: "radio", name: "quality-policy", value: policy.id, checked: selected,
              onChange: () => { policyId.value = policy.id; invalidateSubmission(); },
            }),
            h("span", { class: "quality-radio", "aria-hidden": "true" }),
            h("span", { class: "quality-policy-copy" }, [
              h("span", { class: "quality-policy-title" }, [policy.id, h("span", { class: "quality-policy-mode" }, policyModeLabel(policy.advisor.mode))]),
              h("h4", copy.title),
              h("p", copy.description),
              h("div", { class: "quality-policy-meta" }, [
                h("span", `范围 ${policy.scope}`),
                h("span", `规则摘要 ${shortToken(policy.rules_digest, 10, 4)}`),
                h("span", `报告有效 ${formatDuration(policy.report_ttl_seconds)}`),
              ]),
            ]),
          ]);
        }));
      }

      return h("div", { class: "quality-page" }, [
        h("button", { type: "button", class: "quality-back", onClick: () => navigate({ name: "list" }) }, [icon("back"), "全部检查"]),
        h("div", { class: "quality-hero" }, [
          h("div", {}, [
            h("p", { class: "quality-eyebrow" }, [icon("shield"), "质检 · 新建检查"]),
            h("h2", "提交一份快照，按策略检查。"),
            h("p", "明确指定不可变对象与期望摘要。提交只入队一次检查；检查在服务端异步执行，完成后在原位置查看不可变报告。"),
          ]),
        ]),
        h("form", { class: "quality-form", novalidate: true, onSubmit: (event: Event) => { event.preventDefault(); void submitInspection(); } }, [
          h("section", { class: "quality-form-section" }, [
            h("div", { class: "quality-form-heading" }, [
              h("span", { class: "quality-step-number" }, "1"),
              h("div", {}, [h("h3", "受检对象"), h("p", "质检按 ID 与期望摘要打开固定的只读快照，不接受“最新版本”或可变分支。")]),
            ]),
            h("div", { class: "quality-field-grid" }, [
              h("div", { class: "quality-field" }, [
                h("label", { for: "quality-subject-kind" }, "对象类型"),
                h("select", {
                  id: "quality-subject-kind", class: "quality-input", value: subjectKind.value,
                  onInput: (event: Event) => { subjectKind.value = (event.target as HTMLSelectElement).value; invalidateSubmission(); },
                }, [
                  h("option", { value: "ability_candidate" }, "暂存候选 · ability_candidate"),
                  h("option", { value: "ability_version" }, "已发布版本 · ability_version"),
                ]),
              ]),
              h("div", { class: "quality-field" }, [
                h("label", { for: "quality-subject-id" }, ["对象 ID", h("strong", "*")]),
                h("input", {
                  id: "quality-subject-id", class: "quality-input", type: "text", autocomplete: "off", maxlength: 128,
                  placeholder: "输入不可变对象的 ID", value: subjectId.value,
                  "aria-invalid": idError.value ? "true" : "false", "aria-describedby": idError.value ? "quality-subject-id-error" : undefined,
                  onInput: (event: Event) => { subjectId.value = (event.target as HTMLInputElement).value; invalidateSubmission(); },
                }),
                idError.value && h("p", { id: "quality-subject-id-error", class: "quality-field-error", role: "alert" }, idError.value),
              ]),
            ]),
            h("div", { class: "quality-field", style: "margin-top: 0.85rem; margin-bottom: 0;" }, [
              h("label", { for: "quality-subject-digest" }, ["期望摘要", h("strong", "*"), " 完整 sha256，不接受前几位缩写"]),
              h("input", {
                id: "quality-subject-digest", class: "quality-input quality-mono", type: "text", autocomplete: "off", maxlength: 71, spellcheck: false,
                placeholder: "sha256: 64 位小写十六进制", value: digest.value,
                "aria-invalid": digestError.value ? "true" : "false", "aria-describedby": digestError.value ? "quality-subject-digest-error" : "quality-subject-digest-hint",
                onInput: (event: Event) => { digest.value = (event.target as HTMLInputElement).value; invalidateSubmission(); },
              }),
              digestError.value
                ? h("p", { id: "quality-subject-digest-error", class: "quality-field-error", role: "alert" }, digestError.value)
                : h("p", { id: "quality-subject-digest-hint", class: "quality-field-hint" }, "格式：sha256: + 64 位十六进制。摘要不一致时检查会明确失败，不会改查别的对象。"),
            ]),
          ]),
          h("section", { class: "quality-form-section" }, [
            h("div", { class: "quality-form-heading" }, [
              h("span", { class: "quality-step-number" }, "2"),
              h("div", {}, [h("h3", "检查策略"), h("p", "策略是代码发布时固定的规则与参数，不是请求里的自由 prompt，只能选择版本化策略。")]),
            ]),
            policyArea,
            policyError.value && h("p", { class: "quality-field-error", role: "alert" }, policyError.value),
            h("div", { class: "quality-boundary" }, [
              icon("shield"),
              h("div", {}, [h("strong", "只检查 Skill 文本，不执行脚本，不保证运行效果。"), "不读取脚本、资产、Operations 或 MCP 描述作为检查对象；模型建议仅供人工审阅，质检无权修改候选。"]),
            ]),
          ]),
          submitError.value && h("div", { class: "quality-alert", role: "alert" }, [
            icon("alert"),
            h("div", {}, [h("strong", "检查未提交"), h("p", submitError.value)]),
          ]),
          h("div", { class: "quality-form-footer" }, [
            h("p", {}, "提交后由服务端异步执行；同一次重试沿用幂等键，修改内容会生成新的提交。"),
            h("div", { class: "quality-form-actions" }, [
              h("button", { type: "button", class: "quality-secondary-button", disabled: submitBusy.value, onClick: () => navigate({ name: "list" }) }, "取消"),
              h("button", {
                type: "submit", class: "quality-primary-button",
                disabled: submitBusy.value || policiesState.value !== "ready" || policies.value.length === 0,
              }, submitBusy.value ? "提交中…" : buttonLabel("check", "提交检查")),
            ]),
          ]),
        ]),
      ]);
    }

    function renderDetailProgress(view: InspectionView): VNode {
      return h("section", { class: "quality-progress-card", role: "status" }, [
        h("span", { class: "quality-spinner", "aria-hidden": "true" }),
        h("div", {}, [
          h("h3", view.cancel_requested ? "取消已请求，等待 Worker 收尾。" : view.status === "queued" ? "检查正在排队。" : "检查正在服务端执行。"),
          h("p", {}, [
            `当前阶段：${stageLabel(view.stage)}（${view.stage}）。`,
            view.cancel_requested ? "已请求取消，终态以 Worker 收笔后的记录为准。" : "页面会自动刷新状态；关闭页面只停止等待，不会取消服务端检查。",
            view.advisor.required ? ` 文本顾问：${advisorLabel(view.advisor.status)}。` : " 此策略不调用文本顾问。",
          ]),
        ]),
      ]);
    }

    function renderDetail(): VNode {
      const view = detail.value;
      if (!view && (detailState.value === "loading" || detailState.value === "idle")) {
        return h("div", { class: "quality-page" }, [
          h("button", { type: "button", class: "quality-back", onClick: () => navigate({ name: "list" }) }, [icon("back"), "全部检查"]),
          h("div", { class: "quality-card" }, [h("div", { class: "quality-state", role: "status" }, [h("span", { class: "quality-spinner", "aria-hidden": "true" }), "正在读取检查详情…"])]),
        ]);
      }
      if (!view) {
        return h("div", { class: "quality-page" }, [
          h("button", { type: "button", class: "quality-back", onClick: () => navigate({ name: "list" }) }, [icon("back"), "全部检查"]),
          h("div", { class: "quality-alert", role: "alert" }, [
            icon("alert"),
            h("div", {}, [
              h("strong", "无法读取检查详情"),
              h("p", detailError.value || "检查记录暂时不可用。"),
              screen.value.name === "detail" && h("button", { type: "button", class: "quality-secondary-button", onClick: () => { if (screen.value.name === "detail") void loadDetail(screen.value.id, false); } }, buttonLabel("refresh", "重试")),
            ]),
          ]),
        ]);
      }

      const active = isActiveStatus(view.status);
      const effectiveTone = view.status === "succeeded" && view.verdict ? verdictTone(view.verdict) : statusTone(view.status);
      const titleTone = effectiveTone;
      const detailActions: VNode[] = [
        h("button", {
          type: "button", class: "quality-secondary-button",
          onClick: () => navigate({ name: "new", prefill: {
            kind: view.subject.kind, id: view.subject.id, digest: view.subject.digest, policyId: view.policy.id,
          } }),
        }, buttonLabel("refresh", "重新检查")),
      ];
      if (active && !view.cancel_requested) {
        if (cancelConfirm.value) {
          detailActions.push(h("div", { class: "quality-cancel-confirm", role: "group", "aria-label": "确认取消检查" }, [
            h("span", "确认取消这次检查？"),
            h("button", { type: "button", class: "quality-secondary-button", disabled: cancelBusy.value, onClick: () => { cancelConfirm.value = false; } }, "暂不取消"),
            h("button", { type: "button", class: "quality-secondary-button quality-danger-button", disabled: cancelBusy.value, onClick: () => void confirmCancel() }, cancelBusy.value ? "取消中…" : "确认取消"),
          ]));
        } else {
          detailActions.push(h("button", { type: "button", class: "quality-secondary-button quality-danger-button", disabled: cancelBusy.value, onClick: startCancel }, buttonLabel("cross", "取消检查")));
        }
      }

      const meta = `检查 ID ${view.inspection_id} · 创建于 ${formatDateTime(view.created_at)} · 策略 ${view.policy.id} v${view.policy.version}`;
      const children: (VNode | false | null)[] = [
        h("div", { class: "quality-detail-head" }, [
          h("div", { style: "min-width: 0" }, [
            h("p", { class: "quality-eyebrow" }, [icon("shield"), "质检 · 检查详情"]),
            h("div", { class: "quality-detail-title-row" }, [
              h("h2", { title: view.subject.id }, view.subject.id),
              badge(active ? statusLabel(view.status) : view.verdict ? verdictLabel(view.verdict) : statusLabel(view.status), titleTone),
              view.status === "succeeded" && view.validity === "expired" && badge("报告已过期", "warning"),
              view.cancel_requested && active && badge("取消已请求", "warning"),
            ]),
            h("p", { class: "quality-detail-meta" }, [meta, h("br"), `${subjectKindLabel(view.subject.kind)} · 对象摘要 ${view.subject.digest}`]),
          ]),
          h("div", { class: "quality-detail-actions" }, detailActions),
        ]),
      ];
      if (detailError.value) children.push(h("div", { class: "quality-alert", role: "alert" }, [
        icon("alert"), h("div", {}, [h("strong", "刷新状态失败"), h("p", detailError.value)]),
      ]));
      if (cancelError.value) children.push(h("div", { class: "quality-alert", role: "alert" }, [
        icon("alert"), h("div", {}, [h("strong", "取消检查未完成"), h("p", cancelError.value)]),
      ]));
      if (view.error) children.push(h("div", { class: "quality-alert", role: "alert" }, [
        icon("alert"), h("div", {}, [h("strong", "检查执行失败"), h("p", `${view.error.message}（${view.error.code}）${view.error.retryable ? " · 可重新提交" : ""}`)]),
      ]));
      if (active) {
        children.push(renderDetailProgress(view));
      } else if (view.status === "succeeded") {
        if (view.report) children.push(renderReport(view.report));
        else children.push(h("div", { class: "quality-alert", role: "alert" }, [icon("alert"), h("div", {}, [h("strong", "报告不可用"), h("p", "检查已完成，但响应没有包含不可变报告。请刷新或联系管理员核对服务端日志。")])])) ;
      } else if (view.status === "cancelled") {
        children.push(h("section", { class: "quality-verdict-card", "data-tone": "neutral" }, [
          h("div", { class: "quality-verdict-icon" }, [icon("minus")]),
          h("div", { class: "quality-verdict-copy" }, [h("div", { class: "quality-verdict-line" }, [h("strong", "检查已取消")]), h("p", "取消后的检查没有签发报告，也不会给出通过或拒绝结论。")]),
        ]));
      } else if (view.status === "failed") {
        children.push(h("section", { class: "quality-verdict-card", "data-tone": "danger" }, [
          h("div", { class: "quality-verdict-icon" }, [icon("cross")]),
          h("div", { class: "quality-verdict-copy" }, [h("div", { class: "quality-verdict-line" }, [h("strong", "检查失败")]), h("p", view.error?.message || "服务端没有提供失败说明，请查看记录或重新提交。")]),
        ]));
      } else {
        children.push(h("section", { class: "quality-verdict-card", "data-tone": "neutral" }, [
          h("div", { class: "quality-verdict-icon" }, [icon("info")]),
          h("div", { class: "quality-verdict-copy" }, [h("div", { class: "quality-verdict-line" }, [h("strong", statusLabel(view.status))]), h("p", `服务端返回了当前页面未识别的状态：${view.status}。未将其视为通过，请刷新或升级页面。`)]),
        ]));
      }
      return h("div", { class: "quality-page" }, [
        h("button", { type: "button", class: "quality-back", onClick: () => navigate({ name: "list" }) }, [icon("back"), "全部检查"]),
        ...children,
      ]);
    }

    function renderCurrent(): VNode {
      if (screen.value.name === "new") return renderNew();
      if (screen.value.name === "detail") return renderDetail();
      return renderList();
    }

    const onPop = (): void => onLocationChange();
    const onHash = (): void => onLocationChange();
    onMounted(() => {
      mounted = true;
      window.addEventListener("popstate", onPop);
      window.addEventListener("hashchange", onHash);
      void loadPolicies();
      applyScreen(screen.value);
    });
    onBeforeUnmount(() => {
      mounted = false;
      window.removeEventListener("popstate", onPop);
      window.removeEventListener("hashchange", onHash);
      clearPoll();
      listAbort?.abort();
      detailAbort?.abort();
      if (toastTimer) clearTimeout(toastTimer);
      toastTimer = null;
    });

    return () => h("div", { class: "quality-workbench", "data-quality-screen": screen.value.name }, [
      renderSidebar(),
      h("section", { class: "quality-workspace", "aria-label": "质检工作区" }, [
        renderTopbar(),
        h("div", { class: "quality-scroll", tabindex: -1 }, [renderCurrent()]),
      ]),
      toast.value && h("div", { class: "quality-toast", "data-tone": toast.value.tone, role: "status", "aria-live": "polite" }, [
        h("div", {}, [icon(toast.value.tone === "danger" ? "alert" : "check"), toast.value.message]),
      ]),
    ]);
  },
});
