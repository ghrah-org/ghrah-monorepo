// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** QualityStageStepper 原始模板：六阶段节点与当前进度。 */

export const STEPPER_TEMPLATE = `
<div class="quality-stepper" role="list">
  <div
    v-for="node in nodes"
    :key="node.key"
    :class="['quality-step', 'is-' + node.state]"
    role="listitem"
  >
    <span class="quality-step-node" aria-hidden="true">{{ node.glyph }}</span>
    <span class="quality-step-label">{{ stageTitle(node.key) }}</span>
    <span class="quality-step-note">{{ node.note }}</span>
  </div>
</div>
<p class="quality-step-current">
  <span>{{ currentNote }}</span>
  <span class="quality-step-count">{{ itemsLabel }}</span>
</p>
`;
