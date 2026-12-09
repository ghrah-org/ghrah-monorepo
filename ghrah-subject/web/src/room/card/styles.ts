// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
// SPDX-License-Identifier: Apache-2.0

import { contentStyles, surfaceStyles } from "./surface-styles.ts";

/** Room 卡片的样式由会话容器挂载一次。 */
export const roomCardStyles = `
${surfaceStyles}
@scope (.room-card-surface) {
.room-message-row {
  --room-avatar-size: 2.5rem;
  display: grid;
  grid-template-columns: var(--room-avatar-size) minmax(0, 1fr);
  gap: var(--spacing-3);
  min-inline-size: 0;
  padding: var(--spacing-2) var(--spacing-3);
}

.room-message-avatar {
  display: grid;
  place-items: center;
  inline-size: var(--room-avatar-size);
  block-size: var(--room-avatar-size);
  border: var(--ghrah-ui-border-width, 1px) solid var(--room-avatar-ring, var(--color-text-subtle));
  border-radius: 50%;
  color: var(--color-text);
  font-weight: 600;
}

@media (max-width: 760px) {
  .room-message-row {
    --room-avatar-size: 2rem;
  }
}

.turn-card {
  border-radius: var(--radius-lg);
}

.turn-card[data-expanded="true"] {
  background: var(--row-tint-expanded, transparent);
}

@media (hover: hover) {
  .turn-card:hover {
    background: var(--row-tint-hover, transparent);
  }
}

.tc-last,
.tc-injected {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tc-body:not([hidden]) {
  overflow-wrap: anywhere;
  padding-block: var(--spacing-2);
}

.tc-timeline {
  display: grid;
  gap: 0.375rem;
}

.tc-skeleton,
.tc-empty,
.tc-recovery,
.insert-waiting {
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.tc-error {
  color: var(--color-danger);
}

.tc-reply {
  margin-block: var(--spacing-2);
}

.tc-recovery {
  padding-inline-start: var(--spacing-2);
  border-inline-start: 2px solid var(--color-selected-line);
  overflow-wrap: anywhere;
}

.tc-head,
.tc-ident,
.tc-activity {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 0.375rem;
  min-width: 0;
}

.tc-head {
  align-items: center;
}

.tc-name {
  color: color-mix(in srgb, var(--room-avatar-ring, var(--color-text)) 95%, var(--color-text));
  font-weight: 600;
}

.tc-name,
.tc-activity {
  overflow-wrap: anywhere;
}

.tc-time,
.tc-elapsed,
.tc-badge--compact,
.tc-trigger,
.tc-activity {
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}
.tc-time,
.tc-elapsed {
  font-variant-numeric: tabular-nums;
}
.tc-phase-dot {
  inline-size: 0.375rem;
  block-size: 0.375rem;
  border-radius: 50%;
  align-self: center;
  background: var(--color-text-subtle);
}
.tc-phase--done {
  background: var(--color-success);
}
.tc-phase--waiting_hitl,
.tc-phase--waiting_human_input,
.tc-phase--interrupted {
  background: var(--color-warn);
}
.tc-phase--failed,
.tc-phase--aborted,
.tc-phase--rolled_back {
  background: var(--color-danger);
}
.tc-toggle {
  display: grid;
  flex: none;
  place-items: center;
  inline-size: 1.75rem;
  block-size: 1.75rem;
  margin-inline-start: auto;
  padding: 0;
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-muted);
}
.tc-toggle:hover {
  background: var(--color-surface-2);
}
.tc-chevron {
  inline-size: 0.4375rem;
  block-size: 0.4375rem;
  border-inline-end: var(--ghrah-ui-border-width, 1px) solid currentColor;
  border-block-end: var(--ghrah-ui-border-width, 1px) solid currentColor;
  transform: rotate(45deg);
}
.tc-toggle[aria-expanded="true"] .tc-chevron {
  transform: rotate(225deg);
}
.tc-trigger {
  margin: 0;
  overflow-wrap: anywhere;
}
@media (max-width: 760px) {
  .tc-time {
    display: none;
  }
}

.tc-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 0.375rem;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  font-variant-numeric: tabular-nums;
}

.node {
  display: grid;
  grid-template-columns: 0.75rem minmax(0, 1fr);
  gap: var(--spacing-2);
}
.node-rail {
  display: grid;
  justify-items: center;
  padding-block-start: 0.5rem;
}
.node-dot {
  inline-size: 0.375rem;
  block-size: 0.375rem;
  border-radius: 50%;
}
.node-main {
  min-inline-size: 0;
  font-size: var(--font-ui-note);
}
.node-verb,
.node-title {
  margin-inline-end: 0.375rem;
}
.node-verb {
  font-weight: 600;
}
.node-meta {
  color: var(--color-text-muted);
  font-variant-numeric: tabular-nums;
}
.node-error,
.node-status--failed {
  color: var(--color-danger);
}
.node-main p {
  margin: 0;
}
.node-detail {
  margin-inline-start: var(--spacing-2);
}

${contentStyles}

.tc-wait {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: var(--spacing-2);
  padding: var(--spacing-2);
  border-inline-start: 2px solid var(--color-warn);
  font-size: var(--font-ui-note);
}
.tc-wait p {
  margin: 0;
}
.tc-wait-content {
  min-inline-size: 0;
  overflow-wrap: anywhere;
}
.tc-wait-reply-hint {
  color: var(--color-text-muted);
}

.insert-note--inline {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.tc-abort-error,
.tc-abort-notice {
  font-size: var(--font-ui-note);
}
.tc-abort-error {
  color: var(--color-danger);
}
.tc-abort-notice {
  color: var(--color-text-muted);
}

.delivery-list {
  list-style: none;
  margin: 0.25rem 0 0;
  padding: 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}
.delivery-recipient {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  column-gap: var(--ghrah-ui-space-text-5, 0.625em);
  overflow-wrap: anywhere;
}
.delivery-name {
  color: var(--color-text);
}
.delivery-error {
  color: var(--color-danger);
  flex-basis: 100%;
}

.tc-main { min-inline-size: 0; }
.room-message-avatar, .tc-toggle { box-sizing: border-box; }
.tc-toggle { cursor: pointer; }
.tc-body[hidden] { display: none; }
.tc-main :focus-visible, .delivery-list :focus-visible, .room-card-dialog :focus-visible {
  outline: 2px solid var(--color-selected-line);
  outline-offset: 2px;
}
.tc-live {
  position: absolute;
  inline-size: 1px;
  block-size: 1px;
  clip-path: inset(50%);
  overflow: hidden;
  white-space: nowrap;
}
.room-entry-content img, .room-entry-content video { max-inline-size: 100%; border-radius: 0.25rem; }
.room-entry-content audio { inline-size: 100%; }
.room-entry-content a { text-decoration: underline; }
.room-entry-content summary, .node-detail summary, .node-main > details > summary { cursor: pointer; }
.room-entry-content pre { margin: 0; }
.ui-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-block-size: 2rem;
  padding: var(--ghrah-ui-space-text-2, 0.25em) var(--ghrah-ui-space-text-6, 0.75em);
  border: none;
  border-radius: 0.25rem;
  color: var(--color-text);
  cursor: pointer;
  font-family: inherit; font-size: var(--ghrah-ui-font-size-caption, 0.75rem); font-weight: 500; line-height: 1;
  white-space: nowrap;
}
.ui-button.btn-xs { min-block-size: 1.375rem; padding-inline: var(--ghrah-ui-space-text-5, 0.625em); }
.btn-ghost { background: transparent; }
.btn-secondary { background: var(--color-surface-2); }
.btn-ghost:hover, .btn-secondary:hover { background: var(--color-surface-3); }
.btn-primary { color: var(--color-on-action); background: var(--color-action); }
.btn-primary:hover { background: color-mix(in srgb, var(--color-action) 88%, var(--color-on-action)); }
.btn-danger { color: var(--color-danger); background: color-mix(in srgb, var(--color-danger) 12%, var(--color-surface)); }
.btn-danger:hover { background: color-mix(in srgb, var(--color-danger) 20%, var(--color-surface)); }
.ui-button:disabled { opacity: 0.5; cursor: not-allowed; }
.room-card-dialog {
  box-sizing: border-box;
  inline-size: min(25rem, calc(100% - 3rem));
  max-block-size: min(52rem, calc(100vh - 3rem));
  padding: 0;
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: 0.875rem;
  color: var(--color-text);
  background: var(--color-surface);
  box-shadow: 0 1.5rem 4rem rgba(18, 24, 38, 0.24);
}
.room-card-dialog::backdrop { background: rgba(24, 28, 38, 0.48); }
.room-card-dialog header { padding: 1.125rem 1.25rem 1rem; border-bottom: var(--ghrah-ui-border-width, 1px) solid var(--color-border); }
.room-card-dialog h2 { margin: 0; font-size: 1rem; font-weight: 400; line-height: 1.5; }
.room-card-dialog p { margin: 0; padding: 1.25rem; color: var(--room-dialog-message); font-size: var(--font-ui-body); line-height: 1.6; }
.room-card-dialog footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--ghrah-ui-space-text-6, 0.75em);
  padding: 0.875rem 1.25rem;
  border-top: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  background: var(--color-surface-2);
}
}
`;
