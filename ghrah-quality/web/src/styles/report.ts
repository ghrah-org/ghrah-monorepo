// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** Original quality report scoped CSS, scoped under .ghrah-quality-root. */
export const reportCss = `.ghrah-quality-root .quality-report {
  display: flex;
  flex-direction: column;
  gap: var(--quality-spacing-2);
}

.ghrah-quality-root .quality-verdict {
  display: flex;
  gap: var(--quality-spacing-3);
  align-items: center;
  padding: var(--quality-spacing-3);
  border: 1px solid var(--quality-color-border);
  border-radius: var(--quality-radius-md);
  background: var(--quality-color-surface-2);
}

.ghrah-quality-root .quality-verdict-dot {
  width: 0.5rem;
  height: 0.5rem;
  border-radius: 50%;
  background: currentColor;
}

.ghrah-quality-root .quality-verdict.is-pass {
  color: var(--quality-color-success);
}

.ghrah-quality-root .quality-verdict.is-pass_with_warn {
  color: var(--quality-color-warn);
}

.ghrah-quality-root .quality-verdict.is-reject {
  color: var(--quality-color-danger);
}

.ghrah-quality-root .quality-verdict-text {
  min-width: 0;
}

.ghrah-quality-root .quality-verdict-label {
  margin: 0;
  font-size: var(--quality-font-ui-body);
  font-weight: 600;
}

.ghrah-quality-root .quality-verdict-note {
  margin: 0.125rem 0 0;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-verdict-counts {
  display: flex;
  gap: var(--quality-spacing-4);
  margin: 0 0 0 auto;
  font-family: var(--quality-font-ui-code);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-verdict-counts div {
  display: flex;
  gap: 0.25rem;
}

.ghrah-quality-root .quality-verdict-counts dt {
  color: var(--quality-color-text-subtle);
}

.ghrah-quality-root .quality-verdict-counts dd {
  margin: 0;
  color: var(--quality-color-text-muted);
}

.ghrah-quality-root .quality-section-title {
  margin: var(--quality-spacing-3) 0 0;
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-eyebrow);
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.ghrah-quality-root .quality-items {
  display: flex;
  flex-direction: column;
  gap: var(--quality-spacing-2);
}

.ghrah-quality-root .quality-item {
  padding: var(--quality-spacing-3);
  border: 1px solid var(--quality-color-border);
  border-radius: var(--quality-radius-md);
  background: var(--quality-color-surface-1);
}

.ghrah-quality-root .quality-item.is-fail {
  border-color: var(--quality-color-warn-border, var(--quality-color-border-strong));
}

.ghrah-quality-root .quality-item-head {
  display: flex;
  flex-wrap: wrap;
  gap: var(--quality-spacing-2);
  align-items: baseline;
}

.ghrah-quality-root .quality-item-id {
  color: var(--quality-color-text-subtle);
}

.ghrah-quality-root .quality-item-name {
  color: var(--quality-color-text);
  font-size: var(--quality-font-ui-note);
  font-weight: 600;
}

.ghrah-quality-root .quality-item-status {
  padding: 0 0.375rem;
  border-radius: var(--quality-radius-sm);
  font-size: var(--quality-font-ui-eyebrow);
  font-weight: 600;
}

.ghrah-quality-root .quality-item-status.is-pass {
  color: var(--quality-color-success);
}

.ghrah-quality-root .quality-item-status.is-fail {
  color: var(--quality-color-warn);
}

.ghrah-quality-root .quality-item-status.is-skip {
  color: var(--quality-color-text-subtle);
}

.ghrah-quality-root .quality-item-priority {
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-location {
  color: var(--quality-color-text-subtle);
  font-family: var(--quality-font-ui-code);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-item-body {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  margin: var(--quality-spacing-2) 0 0;
}

.ghrah-quality-root .quality-item-row {
  display: flex;
  gap: var(--quality-spacing-2);
}

.ghrah-quality-root .quality-item-row dt {
  flex: 0 0 4.5rem;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-item-row dd {
  min-width: 0;
  margin: 0;
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-item-row.is-suggestion dd {
  color: var(--quality-color-text);
}

.ghrah-quality-root .quality-evidence {
  margin: 0;
  padding-left: var(--quality-spacing-3);
  color: var(--quality-color-text-subtle);
}

.ghrah-quality-root .quality-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-table th {
  padding: 0.375rem var(--quality-spacing-2);
  border-bottom: 1px solid var(--quality-color-border);
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
  font-weight: 600;
  text-align: left;
}

.ghrah-quality-root .quality-table td {
  padding: var(--quality-spacing-2);
  border-bottom: 1px solid var(--quality-color-border);
  color: var(--quality-color-text);
  vertical-align: top;
}

.ghrah-quality-root .quality-table tr:last-child td {
  border-bottom: 0;
}

.ghrah-quality-root .quality-mono {
  font-family: var(--quality-font-ui-code);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-reserved {
  margin: var(--quality-spacing-2) 0 0;
  padding: var(--quality-spacing-2);
  border: 1px dashed var(--quality-color-border-strong);
  border-radius: var(--quality-radius-md);
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-note {
  margin: var(--quality-spacing-2) 0 0;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
}

`;
