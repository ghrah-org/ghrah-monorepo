// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** Original quality dialog scoped CSS, scoped under .ghrah-quality-root. */
export const dialogCss = `.ghrah-quality-root .quality-field {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  margin-bottom: var(--quality-spacing-3);
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-field-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--quality-spacing-3);
}

.ghrah-quality-root .quality-picker {
  overflow: hidden;
  border: 1px solid var(--quality-color-border-strong);
  border-radius: var(--quality-radius-md);
  background: var(--quality-color-bg);
}

.ghrah-quality-root .quality-picker-search {
  padding: 0.375rem;
  border-bottom: 1px solid var(--quality-color-border);
}

.ghrah-quality-root .quality-picker-empty {
  padding: 0.75rem;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-picker-list {
  max-height: 14rem;
  overflow-y: auto;
  padding: 0.25rem;
}

.ghrah-quality-root .quality-ability-row {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  width: 100%;
  padding: 0.375rem 0.5rem;
  border: 0;
  border-radius: var(--quality-radius-md);
  background: transparent;
  color: var(--quality-color-text-muted);
  text-align: left;
  cursor: pointer;
}

.ghrah-quality-root .quality-ability-row:hover {
  background: var(--quality-color-surface);
}

.ghrah-quality-root .quality-caret {
  width: 0.625rem;
  color: var(--quality-color-text-subtle);
  font-size: 0.625rem;
}

.ghrah-quality-root .quality-ability-title {
  color: var(--quality-color-text);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-ability-meta {
  color: var(--quality-color-text-subtle);
}

.ghrah-quality-root .quality-tag {
  padding: 0 0.375rem;
  border: 1px solid var(--quality-color-border);
  border-radius: 999px;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-ability-count {
  margin-left: auto;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-skill-rows {
  display: flex;
  flex-direction: column;
  padding: 0 0 0.25rem 1.625rem;
}

.ghrah-quality-root .quality-skill-row {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  padding: 0.25rem 0.5rem;
  border: 1px solid transparent;
  border-radius: var(--quality-radius-md);
  background: transparent;
  color: var(--quality-color-text-muted);
  font-family: var(--quality-font-ui-code);
  font-size: var(--quality-font-ui-eyebrow);
  text-align: left;
  cursor: pointer;
}

.ghrah-quality-root .quality-skill-row:hover {
  background: var(--quality-color-surface);
  color: var(--quality-color-text);
}

.ghrah-quality-root .quality-skill-row.is-on {
  border-color: var(--quality-color-border-strong);
  background: var(--quality-color-selected);
  color: var(--quality-color-text);
}

.ghrah-quality-root .quality-skill-mark {
  width: 0.75rem;
  color: var(--quality-color-success);
}

.ghrah-quality-root .quality-picked {
  min-height: 1.25rem;
  margin: 0;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-mono {
  color: var(--quality-color-text-muted);
  font-family: var(--quality-font-ui-code);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-check {
  display: flex;
  gap: var(--quality-spacing-2);
  align-items: center;
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-note {
  margin: var(--quality-spacing-2) 0 0;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-dialog-error {
  margin: var(--quality-spacing-2) 0 0;
  padding: 0.375rem 0.5rem;
  border: 1px solid var(--quality-color-danger);
  border-radius: var(--quality-radius-md);
  color: var(--quality-color-danger);
  font-size: var(--quality-font-ui-eyebrow);
}

`;
