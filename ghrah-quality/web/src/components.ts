// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 三个展示/输入构件。脚本分别对应 origin 的 quality-stage-stepper.vue、
 * quality-report.vue 与 quality-create-dialog.vue；逻辑尽量复用 model/selectors。
 */

import { computed, defineComponent, ref, watch, type PropType } from "vue";

import { buildStageNodes, stageCurrentNote, stageItemsLabel, type StageKey } from "./model.ts";
import { buildManualInput, buildPickedInput, groupSkillsForPicker, isPicked, missingManualField, toggleExpanded } from "./selectors.ts";
import { DIALOG_TEMPLATE, REPORT_TEMPLATE, STEPPER_TEMPLATE } from "./templates.ts";
import type {
  CreateQualityTaskInput,
  QualityCheckReportView,
  QualityCheckStatusView,
  QualityCheckSummaryView,
  QualityEndpointOption,
  QualitySkillOption,
  QualityTranslator,
} from "./types.ts";

export const QualityStageStepper = defineComponent({
  name: "QualityStageStepper",
  template: STEPPER_TEMPLATE,
  props: {
    task: { type: Object as PropType<QualityCheckSummaryView>, required: true },
    status: { type: Object as PropType<QualityCheckStatusView | undefined>, default: undefined },
    tr: { type: Function as PropType<QualityTranslator>, required: true },
  },
  setup(props) {
    const nodes = computed(() => buildStageNodes(props.task, props.status, props.tr));
    const currentNote = computed(() => stageCurrentNote(props.task, props.status, props.tr));
    const itemsLabel = computed(() => stageItemsLabel(props.task, props.status));
    return {
      nodes,
      currentNote,
      itemsLabel,
      stageTitle: (key: StageKey): string => props.tr(`quality.stage.${key}`),
    };
  },
});

export const QualityReport = defineComponent({
  name: "QualityReport",
  template: REPORT_TEMPLATE,
  props: {
    report: { type: Object as PropType<QualityCheckReportView>, required: true },
    tr: { type: Function as PropType<QualityTranslator>, required: true },
  },
  setup(props) {
    const skill = computed(() => props.report.static.skill);
    const operation = computed(() => props.report.static.operation);
    const verdictText = computed(() => props.tr(`quality.verdict.${props.report.verdict}`));
    return {
      skill,
      operation,
      verdictText,
      itemStatusLabel: (status: string): string => props.tr(`quality.report.itemStatus.${status}`),
      severityLabel: (severity: string): string => props.tr(`quality.report.priorityLevels.${severity}`),
    };
  },
});

export const QualityCreateDialog = defineComponent({
  name: "QualityCreateDialog",
  template: DIALOG_TEMPLATE,
  emits: {
    close: () => true,
    submit: (input: CreateQualityTaskInput) => typeof input === "object" && input !== null,
  },
  props: {
    endpoints: { type: Array as PropType<QualityEndpointOption[]>, required: true },
    skills: { type: Array as PropType<QualitySkillOption[]>, required: true },
    loading: { type: Boolean, default: false },
    submitting: { type: Boolean, default: false },
    submitError: { type: String as PropType<string | null>, default: null },
    endpointsError: { type: String as PropType<string | null>, default: null },
    skillsError: { type: String as PropType<string | null>, default: null },
    tr: { type: Function as PropType<QualityTranslator>, required: true },
  },
  setup(props, { emit }) {
    const modelEndpoint = ref(props.endpoints[0]?.name ?? "");
    watch(
      () => props.endpoints,
      (list) => {
        if (!modelEndpoint.value && list.length > 0) modelEndpoint.value = list[0]?.name ?? "";
      },
    );
    const search = ref("");
    const expanded = ref<Set<string>>(new Set());
    const picked = ref<QualitySkillOption | null>(null);
    const maxTurns = ref("12");
    const maxToolCalls = ref("40");
    const autoStart = ref(false);
    const localError = ref<string | null>(null);
    const manualChoice = ref(false);
    const manualAbility = ref("");
    const manualVersion = ref("");
    const manualSkill = ref("");
    const manualEndpoint = ref("");

    const visibleGroups = computed(() => groupSkillsForPicker(props.skills, search.value));
    const canToggleManual = computed(
      () => !props.skillsError && props.skills.length > 0 && !props.loading,
    );
    const catalogUnavailable = computed(
      () => props.skillsError !== null || (!props.loading && props.skills.length === 0),
    );
    // Manual input is a fallback when no catalog is available, or an explicit user
    // choice. An initially empty catalog while loading must not stick in manual mode.
    const manualMode = computed(() => catalogUnavailable.value || manualChoice.value);
    const showEndpointSelect = computed(
      () => !props.endpointsError && props.endpoints.length > 0,
    );

    function toggle(group: { key: string }): void {
      expanded.value = toggleExpanded(expanded.value, group.key);
    }

    function pick(option: QualitySkillOption): void {
      picked.value = option;
      localError.value = null;
    }

    function isPickedOption(option: QualitySkillOption): boolean {
      return isPicked(picked.value, option);
    }

    function toggleManual(): void {
      if (!canToggleManual.value) return;
      manualChoice.value = !manualMode.value;
      localError.value = null;
    }

    function requestClose(): void {
      emit("close");
    }

    function submit(): void {
      const values = {
        modelEndpoint: modelEndpoint.value,
        maxTurns: maxTurns.value,
        maxToolCalls: maxToolCalls.value,
        autoStart: autoStart.value,
      };
      if (manualMode.value) {
        const manual = {
          ability: manualAbility.value,
          abilityVersion: manualVersion.value,
          skill: manualSkill.value,
          modelEndpoint: manualEndpoint.value,
        };
        if (missingManualField(manual) !== null) {
          localError.value = props.tr("quality.dialog.manualRequired");
          return;
        }
        localError.value = null;
        emit("submit", buildManualInput(manual, values));
        return;
      }
      if (!picked.value) {
        localError.value = props.tr("quality.dialog.errorPick");
        return;
      }
      localError.value = null;
      emit("submit", buildPickedInput(picked.value, values));
    }

    return {
      modelEndpoint,
      search,
      expanded,
      picked,
      maxTurns,
      maxToolCalls,
      autoStart,
      localError,
      manualMode,
      manualAbility,
      manualVersion,
      manualSkill,
      manualEndpoint,
      visibleGroups,
      canToggleManual,
      showEndpointSelect,
      toggle,
      pick,
      isPicked: isPickedOption,
      toggleManual,
      requestClose,
      submit,
    };
  },
});
