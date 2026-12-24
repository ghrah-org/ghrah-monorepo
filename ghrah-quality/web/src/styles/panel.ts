// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** Original quality panel scoped CSS, scoped under .ghrah-quality-root. */
export const panelCss = `.ghrah-quality-root .quality-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  color: var(--quality-color-text);
}

.ghrah-quality-root .quality-header {
  display: flex;
  flex: 0 0 auto;
  gap: var(--quality-spacing-4);
  align-items: flex-start;
  justify-content: space-between;
  padding: var(--quality-spacing-4) var(--quality-spacing-4) var(--quality-spacing-3);
  border-bottom: 1px solid var(--quality-color-border);
}

.ghrah-quality-root .quality-title {
  margin: 0.25rem 0 0;
  font-size: 1.0625rem;
  font-weight: 600;
}

.ghrah-quality-root .quality-title-id {
  color: var(--quality-color-text-subtle);
  font-weight: 400;
}

.ghrah-quality-root .quality-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
  margin: 0.375rem 0 0;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-header-actions {
  display: flex;
  gap: var(--quality-spacing-2);
  align-items: center;
}

.ghrah-quality-root .quality-project {
  padding: 0 0.5rem;
  border: 1px solid var(--quality-color-border);
  border-radius: 999px;
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-notice {
  margin: 0;
  padding: 0.5rem var(--quality-spacing-4);
  border-bottom: 1px solid var(--quality-color-border);
  background: var(--quality-color-surface-2);
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-notice.is-error {
  color: var(--quality-color-danger);
}

.ghrah-quality-root .quality-flash {
  margin: 0;
  padding: 0.375rem var(--quality-spacing-4);
  border-bottom: 1px solid var(--quality-color-border);
  color: var(--quality-color-success);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-body {
  display: grid;
  grid-template-columns: clamp(18rem, 28%, 23rem) minmax(0, 1fr);
  flex: 1;
  min-height: 0;
}

.ghrah-quality-root .quality-list {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--quality-color-border);
}

.ghrah-quality-root .quality-list-head {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  gap: var(--quality-spacing-2);
  padding: var(--quality-spacing-3);
  border-bottom: 1px solid var(--quality-color-border);
}

.ghrah-quality-root .quality-list-title {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem;
}

.ghrah-quality-root .quality-filter {
  padding: 0.0625rem 0.4375rem;
  border: 1px solid var(--quality-color-border);
  border-radius: 999px;
  background: transparent;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
  cursor: pointer;
}

.ghrah-quality-root .quality-filter.is-on {
  border-color: var(--quality-color-border-strong);
  background: var(--quality-color-surface-2);
  color: var(--quality-color-text);
}

.ghrah-quality-root .quality-rows {
  flex: 1;
  min-height: 0;
  margin: 0;
  padding: 0.375rem;
  overflow-y: auto;
  list-style: none;
}

.ghrah-quality-root .quality-row {
  display: flex;
  flex-direction: column;
  gap: 0.1875rem;
  width: 100%;
  margin-bottom: 0.25rem;
  padding: 0.5rem 0.625rem;
  border: 1px solid transparent;
  border-radius: var(--quality-radius-md);
  background: transparent;
  color: var(--quality-color-text-muted);
  text-align: left;
  cursor: pointer;
}

.ghrah-quality-root .quality-row:hover {
  background: var(--quality-color-surface);
}

.ghrah-quality-root .quality-row.is-on {
  border-color: var(--quality-color-border-strong);
  background: var(--quality-color-selected);
}

.ghrah-quality-root .quality-row-top {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  min-width: 0;
}

.ghrah-quality-root .quality-dot {
  flex: 0 0 auto;
  width: 0.375rem;
  height: 0.375rem;
  border-radius: 50%;
  background: var(--quality-color-text-subtle);
}

.ghrah-quality-root .quality-dot.is-done {
  background: var(--quality-color-success);
}

.ghrah-quality-root .quality-dot.is-failed {
  background: var(--quality-color-danger);
}

.ghrah-quality-root .quality-dot.is-running,
.ghrah-quality-root .quality-dot.is-queued {
  background: var(--quality-color-warn);
}

.ghrah-quality-root .quality-dot.is-cancelled {
  background: var(--quality-color-text-muted);
}

.ghrah-quality-root .quality-row-skill {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  color: var(--quality-color-text);
  font-size: var(--quality-font-ui-note);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ghrah-quality-root .quality-row-time {
  flex: 0 0 auto;
  margin-left: auto;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
  white-space: nowrap;
}

.ghrah-quality-root .quality-row-meta {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  min-width: 0;
  color: var(--quality-color-text-subtle);
  font-family: var(--quality-font-ui-code);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-row-id {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ghrah-quality-root .quality-row-state {
  flex: 0 0 auto;
  color: var(--quality-color-text-muted);
  white-space: nowrap;
}

.ghrah-quality-root .quality-detail {
  min-height: 0;
  padding: var(--quality-spacing-4);
  overflow-y: auto;
}

.ghrah-quality-root .quality-detail-empty {
  display: grid;
  place-items: center;
  height: 100%;
}

.ghrah-quality-root .quality-detail-actions {
  display: flex;
  gap: var(--quality-spacing-2);
  justify-content: flex-end;
  margin-bottom: var(--quality-spacing-2);
}

.ghrah-quality-root .quality-error {
  display: flex;
  gap: var(--quality-spacing-2);
  margin-bottom: var(--quality-spacing-3);
  padding: var(--quality-spacing-2) var(--quality-spacing-3);
  border: 1px solid var(--quality-color-danger);
  border-radius: var(--quality-radius-md);
  color: var(--quality-color-danger);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-kv {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.625rem var(--quality-spacing-4);
  margin: var(--quality-spacing-3) 0 var(--quality-spacing-4);
  padding-bottom: var(--quality-spacing-3);
  border-bottom: 1px solid var(--quality-color-border);
}

.ghrah-quality-root .quality-kv div {
  display: flex;
  flex-direction: column;
  gap: 0.125rem;
}

.ghrah-quality-root .quality-kv dt {
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
  letter-spacing: 0.04em;
  text-transform: uppercase;
}

.ghrah-quality-root .quality-kv dd {
  margin: 0;
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-report-area {
  padding-bottom: var(--quality-spacing-4);
}

.ghrah-quality-root .quality-mono {
  font-family: var(--quality-font-ui-code);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-muted {
  margin: var(--quality-spacing-2) 0;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-note {
  margin: 0;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
}

`;
