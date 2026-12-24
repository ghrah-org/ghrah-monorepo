// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 质检工作台构件（能力坞/页面）。由宿主或独立引导脚本挂载：
 * 嵌入环境传 `host`（ObserverHost，仅使用 request）；独立部署不传 host 时，
 * 由 `window.__GHRAH_QUALITY_CONFIG__` / URL 查询参数提供 API base 与静态目录。
 */

import { computed, defineComponent, onMounted, onUnmounted, watch, type PropType } from "vue";

import type { QualityRequestHost } from "./api.ts";
import { QualityCreateDialog, QualityReport, QualityStageStepper } from "./components.ts";
import { FILTERS, type StageKey } from "./model.ts";
import { installQualityStyles } from "./styles.ts";
import { PANEL_TEMPLATE } from "./templates.ts";
import type {
  CreateQualityTaskInput,
  QualityCheckSummaryView,
  QualityFilter,
  QualityRuntimeConfig,
} from "./types.ts";
import { createWorkbench } from "./workbench.ts";

export const QualityView = defineComponent({
  name: "QualityView",
  template: PANEL_TEMPLATE,
  components: {
    QualityStageStepper,
    QualityReport,
    QualityCreateDialog,
  },
  props: {
    projectId: { type: String, default: "" },
    projectName: { type: String, default: "" },
    host: { type: Object as PropType<QualityRequestHost | undefined>, default: undefined },
    config: { type: Object as PropType<QualityRuntimeConfig | undefined>, default: undefined },
    locale: { type: String, default: undefined },
  },
  setup(props) {
    const quality = createWorkbench({
      projectId: props.projectId,
      projectName: props.projectName,
      host: props.host,
      config: props.config,
      locale: props.locale,
    });

    const reportPlaceholder = computed(() => {
      const state = quality.selectedTask.value?.state;
      if (state === "pending") return quality.t("quality.createNotRun");
      if (state === "failed") return quality.t("quality.report.failedHint");
      return quality.t("quality.report.pending");
    });

    function filterLabel(key: QualityFilter): string {
      return quality.t(`quality.filter.${key}`);
    }

    function setFilter(key: QualityFilter): void {
      quality.filter.value = key;
    }

    function rowTime(value: string | null | undefined): string {
      return quality.formatTime(value).slice(11);
    }

    function onMountedWorkbench(): void {
      installQualityStyles();
      void quality.loadProject(props.projectId || null);
    }

    watch(
      () => props.projectId,
      (next) => {
        void quality.loadProject(next || null);
      },
    );

    onMounted(onMountedWorkbench);
    onUnmounted(() => {
      quality.dispose();
    });

    return {
      ...quality,
      FILTERS,
      reportPlaceholder,
      filterLabel,
      setFilter,
      rowTime,
      stageTitle(key: StageKey): string {
        return quality.t(`quality.stage.${key}`);
      },
      setDialogOpen(open: boolean): void {
        quality.dialogOpen.value = open;
      },
      setSelectedId(checkId: string | null): void {
        quality.selectedId.value = checkId;
      },
      setFlash(message: string): void {
        quality.showFlash(message);
      },
      submitCreateInput(input: CreateQualityTaskInput): Promise<void> {
        return quality.submitCreate(input);
      },
      taskStateLabel(state: QualityCheckSummaryView["state"]): string {
        return quality.stateLabel(state);
      },
    };
  },
});
