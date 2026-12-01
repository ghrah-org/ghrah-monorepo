<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import type { QualityCheckReportView } from "@ghrah/protocol";
import { computed } from "vue";
import { useI18n } from "vue-i18n";

const props = defineProps<{ report: QualityCheckReportView }>();
const { t } = useI18n();

const skill = computed(() => props.report.static.skill);
const operation = computed(() => props.report.static.operation);
</script>

<template>
  <section class="quality-report">
    <div :class="['quality-verdict', `is-${report.verdict}`]">
      <span class="quality-verdict-dot" aria-hidden="true"></span>
      <div class="quality-verdict-text">
        <p class="quality-verdict-label">{{ t(`quality.verdict.${report.verdict}`) }}</p>
        <p class="quality-verdict-note">{{ t("quality.report.advisory") }}</p>
      </div>
      <dl class="quality-verdict-counts">
        <div>
          <dt>{{ t("quality.report.counts.pass") }}</dt>
          <dd>{{ skill.counts.pass }}</dd>
        </div>
        <div>
          <dt>{{ t("quality.report.counts.warn") }}</dt>
          <dd>{{ skill.counts.warn }}</dd>
        </div>
        <div>
          <dt>{{ t("quality.report.counts.fail") }}</dt>
          <dd>{{ skill.counts.fail }}</dd>
        </div>
        <div>
          <dt>{{ t("quality.report.counts.unresolved") }}</dt>
          <dd>{{ report.unresolved.length }}</dd>
        </div>
      </dl>
    </div>

    <h3 class="quality-section-title">{{ t("quality.report.skillGroup") }}</h3>
    <div class="quality-items">
      <article
        v-for="item in skill.items"
        :key="item.id"
        :class="['quality-item', `is-${item.status}`]"
      >
        <header class="quality-item-head">
          <span class="quality-mono quality-item-id">{{ item.id }}</span>
          <span class="quality-item-name">{{ item.name }}</span>
          <span :class="['quality-item-status', `is-${item.status}`]">
            {{ t(`quality.report.itemStatus.${item.status}`) }}
          </span>
          <span class="quality-item-priority">
            {{ t("quality.report.priority") }} ·
            {{ t(`quality.report.priorityLevels.${item.severity}`) }}
          </span>
          <span class="quality-mono quality-location">{{ item.location }}</span>
        </header>
        <dl class="quality-item-body">
          <div v-if="item.criterion" class="quality-item-row">
            <dt>{{ t("quality.report.checkPoint") }}</dt>
            <dd>{{ item.criterion }}</dd>
          </div>
          <div v-if="item.detail" class="quality-item-row">
            <dt>
              {{ item.status === "fail" ? t("quality.report.issue") : t("quality.report.finding") }}
            </dt>
            <dd>{{ item.detail }}</dd>
          </div>
          <div v-if="item.evidence.length" class="quality-item-row">
            <dt>{{ t("quality.report.basis") }}</dt>
            <dd>
              <ul class="quality-evidence">
                <li v-for="line in item.evidence" :key="line" class="quality-mono">{{ line }}</li>
              </ul>
            </dd>
          </div>
          <div v-if="item.suggestion" class="quality-item-row is-suggestion">
            <dt>{{ t("quality.report.suggestion") }}</dt>
            <dd>{{ item.suggestion }}</dd>
          </div>
        </dl>
      </article>
    </div>

    <p v-for="item in skill.reserved" :key="item.id" class="quality-reserved">
      <strong>{{ item.id }}</strong> · {{ t("quality.report.reserved") }} · {{ item.reason }}
    </p>
    <p v-if="report.unresolved.length" class="quality-reserved">
      {{ t("quality.report.unresolved") }}
      <strong v-for="id in report.unresolved" :key="id">{{ id }}</strong>
    </p>

    <h3 class="quality-section-title">{{ t("quality.report.operationGroup") }}</h3>
    <table class="quality-table">
      <thead>
        <tr>
          <th scope="col">{{ t("quality.report.id") }}</th>
          <th scope="col">{{ t("quality.report.item") }}</th>
          <th scope="col">{{ t("quality.report.status") }}</th>
          <th scope="col">{{ t("quality.report.location") }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in operation.items" :key="item.id">
          <td class="quality-mono">{{ item.id }}</td>
          <td>{{ item.name }}</td>
          <td>{{ t(`quality.report.itemStatus.${item.status}`) }}</td>
          <td class="quality-mono quality-location">{{ item.location }}</td>
        </tr>
      </tbody>
    </table>

    <p class="quality-note">
      {{ t("quality.report.coverage") }}：skill={{ report.coverage.skill }} · operation={{
        report.coverage.operation
      }}
    </p>
    <p class="quality-note">{{ t("quality.report.reproducible") }}</p>
  </section>
</template>

<style scoped>
.quality-report {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
}

.quality-verdict {
  display: flex;
  gap: var(--spacing-3);
  align-items: center;
  padding: var(--spacing-3);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface-2);
}

.quality-verdict-dot {
  width: 0.5rem;
  height: 0.5rem;
  border-radius: 50%;
  background: currentColor;
}

.quality-verdict.is-pass {
  color: var(--color-success);
}

.quality-verdict.is-pass_with_warn {
  color: var(--color-warn);
}

.quality-verdict.is-reject {
  color: var(--color-danger);
}

.quality-verdict-text {
  min-width: 0;
}

.quality-verdict-label {
  margin: 0;
  font-size: var(--font-ui-body);
  font-weight: 600;
}

.quality-verdict-note {
  margin: 0.125rem 0 0;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.quality-verdict-counts {
  display: flex;
  gap: var(--spacing-4);
  margin: 0 0 0 auto;
  font-family: var(--font-ui-code);
  font-size: var(--font-ui-eyebrow);
}

.quality-verdict-counts div {
  display: flex;
  gap: 0.25rem;
}

.quality-verdict-counts dt {
  color: var(--color-text-subtle);
}

.quality-verdict-counts dd {
  margin: 0;
  color: var(--color-text-muted);
}

.quality-section-title {
  margin: var(--spacing-3) 0 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-eyebrow);
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.quality-items {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
}

.quality-item {
  padding: var(--spacing-3);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface-1);
}

.quality-item.is-fail {
  border-color: var(--color-warn-border, var(--color-border-strong));
}

.quality-item-head {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-2);
  align-items: baseline;
}

.quality-item-id {
  color: var(--color-text-subtle);
}

.quality-item-name {
  color: var(--color-text);
  font-size: var(--font-ui-note);
  font-weight: 600;
}

.quality-item-status {
  padding: 0 0.375rem;
  border-radius: var(--radius-sm);
  font-size: var(--font-ui-eyebrow);
  font-weight: 600;
}

.quality-item-status.is-pass {
  color: var(--color-success);
}

.quality-item-status.is-fail {
  color: var(--color-warn);
}

.quality-item-status.is-skip {
  color: var(--color-text-subtle);
}

.quality-item-priority {
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.quality-location {
  color: var(--color-text-subtle);
  font-family: var(--font-ui-code);
  font-size: var(--font-ui-eyebrow);
}

.quality-item-body {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  margin: var(--spacing-2) 0 0;
}

.quality-item-row {
  display: flex;
  gap: var(--spacing-2);
}

.quality-item-row dt {
  flex: 0 0 4.5rem;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.quality-item-row dd {
  min-width: 0;
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.quality-item-row.is-suggestion dd {
  color: var(--color-text);
}

.quality-evidence {
  margin: 0;
  padding-left: var(--spacing-3);
  color: var(--color-text-subtle);
}

.quality-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--font-ui-note);
}

.quality-table th {
  padding: 0.375rem var(--spacing-2);
  border-bottom: 1px solid var(--color-border);
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
  font-weight: 600;
  text-align: left;
}

.quality-table td {
  padding: var(--spacing-2);
  border-bottom: 1px solid var(--color-border);
  color: var(--color-text);
  vertical-align: top;
}

.quality-table tr:last-child td {
  border-bottom: 0;
}

.quality-mono {
  font-family: var(--font-ui-code);
  font-size: var(--font-ui-eyebrow);
}

.quality-reserved {
  margin: var(--spacing-2) 0 0;
  padding: var(--spacing-2);
  border: 1px dashed var(--color-border-strong);
  border-radius: var(--radius-md);
  color: var(--color-text-muted);
  font-size: var(--font-ui-eyebrow);
}

.quality-note {
  margin: var(--spacing-2) 0 0;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}
</style>
