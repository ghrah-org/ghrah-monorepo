// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** QualityReport 原始模板：结论、覆盖、静态项、证据/建议与未裁决。 */

export const REPORT_TEMPLATE = `
<section class="quality-report">
  <div :class="['quality-verdict', 'is-' + report.verdict]">
    <span class="quality-verdict-dot" aria-hidden="true"></span>
    <div class="quality-verdict-text">
      <p class="quality-verdict-label">{{ verdictText }}</p>
      <p class="quality-verdict-note">{{ tr("quality.report.advisory") }}</p>
    </div>
    <dl class="quality-verdict-counts">
      <div>
        <dt>{{ tr("quality.report.counts.pass") }}</dt>
        <dd>{{ skill.counts.pass }}</dd>
      </div>
      <div>
        <dt>{{ tr("quality.report.counts.warn") }}</dt>
        <dd>{{ skill.counts.warn }}</dd>
      </div>
      <div>
        <dt>{{ tr("quality.report.counts.fail") }}</dt>
        <dd>{{ skill.counts.fail }}</dd>
      </div>
      <div>
        <dt>{{ tr("quality.report.counts.unresolved") }}</dt>
        <dd>{{ report.unresolved.length }}</dd>
      </div>
    </dl>
  </div>

  <h3 class="quality-section-title">{{ tr("quality.report.skillGroup") }}</h3>
  <div class="quality-items">
    <article
      v-for="item in skill.items"
      :key="item.id"
      :class="['quality-item', 'is-' + item.status]"
    >
      <header class="quality-item-head">
        <span class="quality-mono quality-item-id">{{ item.id }}</span>
        <span class="quality-item-name">{{ item.name }}</span>
        <span :class="['quality-item-status', 'is-' + item.status]">
          {{ itemStatusLabel(item.status) }}
        </span>
        <span class="quality-item-priority">
          {{ tr("quality.report.priority") }} ·
          {{ severityLabel(item.severity) }}
        </span>
        <span class="quality-mono quality-location">{{ item.location }}</span>
      </header>
      <dl class="quality-item-body">
        <div v-if="item.criterion" class="quality-item-row">
          <dt>{{ tr("quality.report.checkPoint") }}</dt>
          <dd>{{ item.criterion }}</dd>
        </div>
        <div v-if="item.detail" class="quality-item-row">
          <dt>
            {{ item.status === "fail" ? tr("quality.report.issue") : tr("quality.report.finding") }}
          </dt>
          <dd>{{ item.detail }}</dd>
        </div>
        <div v-if="item.evidence.length" class="quality-item-row">
          <dt>{{ tr("quality.report.basis") }}</dt>
          <dd>
            <ul class="quality-evidence">
              <li v-for="line in item.evidence" :key="line" class="quality-mono">{{ line }}</li>
            </ul>
          </dd>
        </div>
        <div v-if="item.suggestion" class="quality-item-row is-suggestion">
          <dt>{{ tr("quality.report.suggestion") }}</dt>
          <dd>{{ item.suggestion }}</dd>
        </div>
      </dl>
    </article>
  </div>

  <p v-for="item in skill.reserved" :key="item.id" class="quality-reserved">
    <strong>{{ item.id }}</strong> · {{ tr("quality.report.reserved") }} · {{ item.reason }}
  </p>
  <p v-if="report.unresolved.length" class="quality-reserved">
    {{ tr("quality.report.unresolved") }}
    <strong v-for="id in report.unresolved" :key="id">{{ id }}</strong>
  </p>

  <h3 class="quality-section-title">{{ tr("quality.report.operationGroup") }}</h3>
  <table class="quality-table">
    <thead>
      <tr>
        <th scope="col">{{ tr("quality.report.id") }}</th>
        <th scope="col">{{ tr("quality.report.item") }}</th>
        <th scope="col">{{ tr("quality.report.status") }}</th>
        <th scope="col">{{ tr("quality.report.location") }}</th>
      </tr>
    </thead>
    <tbody>
      <tr v-for="item in operation.items" :key="item.id">
        <td class="quality-mono">{{ item.id }}</td>
        <td>{{ item.name }}</td>
        <td>{{ itemStatusLabel(item.status) }}</td>
        <td class="quality-mono quality-location">{{ item.location }}</td>
      </tr>
    </tbody>
  </table>

  <p class="quality-note">
    {{ tr("quality.report.coverage") }}：skill={{ report.coverage.skill }} · operation={{
      report.coverage.operation
    }}
  </p>
  <p class="quality-note">{{ tr("quality.report.reproducible") }}</p>
</section>
`;
