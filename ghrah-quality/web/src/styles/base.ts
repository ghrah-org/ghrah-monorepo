// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** 工作台作用域基座：原 `--color-*`/`--spacing-*`/`--font-ui-*` 映射到 `--ghrah-ui-*`，缺省回退本页 light/dark；含原生控件与手填样式。 */
export const baseCss = `.ghrah-quality-root {
  --quality-color-text: var(--color-text, var(--ghrah-ui-color-text, #272b38));
  --quality-color-text-muted: var(--color-text-muted, var(--ghrah-ui-color-text-muted, #626c7e));
  --quality-color-text-subtle: var(--color-text-subtle, var(--ghrah-ui-color-text-muted, #737c8d));
  --quality-color-border: var(--color-border, var(--ghrah-ui-color-border, #dfe3ea));
  --quality-color-border-strong: var(--color-border-strong, var(--ghrah-ui-color-border-strong, #c4cbd8));
  --quality-color-bg: var(--color-bg, #f6f7fa);
  --quality-color-surface: var(--color-surface, var(--ghrah-ui-color-surface, #ffffff));
  --quality-color-surface-1: var(--color-surface-1, var(--ghrah-ui-color-surface, #ffffff));
  --quality-color-surface-2: var(--color-surface-2, var(--ghrah-ui-color-field, #f1f3f7));
  --quality-color-selected: var(--color-selected, var(--ghrah-ui-color-selected, #e8eef8));
  --quality-color-success: var(--color-success, var(--ghrah-ui-color-success, #2f7d5b));
  --quality-color-warn: var(--color-warn, var(--ghrah-ui-color-warn, #925c23));
  --quality-color-warn-border: var(--color-warn-border, #d9b880);
  --quality-color-danger: var(--color-danger, var(--ghrah-ui-color-danger, #b53e3e));
  --quality-color-action: var(--color-action, var(--color-accent, var(--ghrah-ui-color-focus, #2f6f9f)));
  --quality-color-on-action: var(--ghrah-ui-color-on-accent, #ffffff);
  --quality-spacing-2: var(--spacing-2, 0.5rem);
  --quality-spacing-3: var(--spacing-3, 0.75rem);
  --quality-spacing-4: var(--spacing-4, 1rem);
  --quality-font-ui-body: var(--font-ui-body, var(--ghrah-ui-font-size-body, 0.875rem));
  --quality-font-ui-note: var(--font-ui-note, var(--ghrah-ui-font-size-secondary, 0.8125rem));
  --quality-font-ui-eyebrow: var(--font-ui-eyebrow, 0.75rem);
  --quality-font-ui-code: var(--font-ui-code, ui-monospace, "SFMono-Regular", "Cascadia Code", Consolas, monospace);
  --quality-radius-sm: var(--radius-sm, var(--ghrah-ui-radius-sm, 0.25rem));
  --quality-radius-md: var(--radius-md, var(--ghrah-ui-radius-md, 0.5rem));
  box-sizing: border-box;
  height: 100%;
  min-height: 0;
  color: var(--quality-color-text);
  font-family: var(--ghrah-ui-font-family, system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif);
  font-size: var(--quality-font-ui-body);
  line-height: 1.45;
  container-type: inline-size;
}

.ghrah-quality-root *,
.ghrah-quality-root *::before,
.ghrah-quality-root *::after {
  box-sizing: border-box;
}

.ghrah-quality-root :where(button, input, select, textarea) {
  font: inherit;
  color: inherit;
}

@media (prefers-color-scheme: dark) {
  .ghrah-quality-root {
    --quality-color-text: var(--color-text, var(--ghrah-ui-color-text, #eef0f5));
    --quality-color-text-muted: var(--color-text-muted, var(--ghrah-ui-color-text-muted, #a4aab6));
    --quality-color-text-subtle: var(--color-text-subtle, var(--ghrah-ui-color-text-muted, #858d9c));
    --quality-color-border: var(--color-border, var(--ghrah-ui-color-border, #343943));
    --quality-color-border-strong: var(--color-border-strong, var(--ghrah-ui-color-border-strong, #4a5260));
    --quality-color-bg: var(--color-bg, #15181d);
    --quality-color-surface: var(--color-surface, var(--ghrah-ui-color-surface, #1d211f));
    --quality-color-surface-1: var(--color-surface-1, var(--ghrah-ui-color-surface, #1d211f));
    --quality-color-surface-2: var(--color-surface-2, var(--ghrah-ui-color-field, #21262e));
    --quality-color-selected: var(--color-selected, var(--ghrah-ui-color-selected, #26354a));
    --quality-color-success: var(--color-success, var(--ghrah-ui-color-success, #6fc79d));
    --quality-color-warn: var(--color-warn, var(--ghrah-ui-color-warn, #d0ab76));
    --quality-color-warn-border: var(--color-warn-border, #8c6a3b);
    --quality-color-danger: var(--color-danger, var(--ghrah-ui-color-danger, #eca59a));
    --quality-color-action: var(--color-action, var(--color-accent, var(--ghrah-ui-color-focus, #86b8c5)));
    --quality-color-on-action: var(--ghrah-ui-color-on-accent, #10202c);
  }
}

.ghrah-quality-root[data-theme="dark"],
[data-theme="dark"] .ghrah-quality-root {
  --quality-color-text: var(--color-text, var(--ghrah-ui-color-text, #eef0f5));
  --quality-color-text-muted: var(--color-text-muted, var(--ghrah-ui-color-text-muted, #a4aab6));
  --quality-color-text-subtle: var(--color-text-subtle, var(--ghrah-ui-color-text-muted, #858d9c));
  --quality-color-border: var(--color-border, var(--ghrah-ui-color-border, #343943));
  --quality-color-border-strong: var(--color-border-strong, var(--ghrah-ui-color-border-strong, #4a5260));
  --quality-color-bg: var(--color-bg, #15181d);
  --quality-color-surface: var(--color-surface, var(--ghrah-ui-color-surface, #1d211f));
  --quality-color-surface-1: var(--color-surface-1, var(--ghrah-ui-color-surface, #1d211f));
  --quality-color-surface-2: var(--color-surface-2, var(--ghrah-ui-color-field, #21262e));
  --quality-color-selected: var(--color-selected, var(--ghrah-ui-color-selected, #26354a));
  --quality-color-success: var(--color-success, var(--ghrah-ui-color-success, #6fc79d));
  --quality-color-warn: var(--color-warn, var(--ghrah-ui-color-warn, #d0ab76));
  --quality-color-warn-border: var(--color-warn-border, #8c6a3b);
  --quality-color-danger: var(--color-danger, var(--ghrah-ui-color-danger, #eca59a));
  --quality-color-action: var(--color-action, var(--color-accent, var(--ghrah-ui-color-focus, #86b8c5)));
  --quality-color-on-action: var(--ghrah-ui-color-on-accent, #10202c);
}

.ghrah-quality-root[data-theme="light"],
[data-theme="light"] .ghrah-quality-root {
  --quality-color-text: var(--color-text, var(--ghrah-ui-color-text, #272b38));
  --quality-color-text-muted: var(--color-text-muted, var(--ghrah-ui-color-text-muted, #626c7e));
  --quality-color-text-subtle: var(--color-text-subtle, var(--ghrah-ui-color-text-muted, #737c8d));
  --quality-color-border: var(--color-border, var(--ghrah-ui-color-border, #dfe3ea));
  --quality-color-border-strong: var(--color-border-strong, var(--ghrah-ui-color-border-strong, #c4cbd8));
  --quality-color-bg: var(--color-bg, #f6f7fa);
  --quality-color-surface: var(--color-surface, var(--ghrah-ui-color-surface, #ffffff));
  --quality-color-surface-1: var(--color-surface-1, var(--ghrah-ui-color-surface, #ffffff));
  --quality-color-surface-2: var(--color-surface-2, var(--ghrah-ui-color-field, #f1f3f7));
  --quality-color-selected: var(--color-selected, var(--ghrah-ui-color-selected, #e8eef8));
  --quality-color-success: var(--color-success, var(--ghrah-ui-color-success, #2f7d5b));
  --quality-color-warn: var(--color-warn, var(--ghrah-ui-color-warn, #925c23));
  --quality-color-warn-border: var(--color-warn-border, #d9b880);
  --quality-color-danger: var(--color-danger, var(--ghrah-ui-color-danger, #b53e3e));
  --quality-color-action: var(--color-action, var(--color-accent, var(--ghrah-ui-color-focus, #2f6f9f)));
  --quality-color-on-action: var(--ghrah-ui-color-on-accent, #ffffff);
}

/* Local replacements for the original host's UiButton/UiSelect/UiTextField primitives. */
.ghrah-quality-root .q-ui-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.375rem;
  padding: 0.375rem 0.75rem;
  border: 1px solid var(--quality-color-border);
  border-radius: var(--quality-radius-sm);
  background: var(--quality-color-surface);
  color: var(--quality-color-text);
  font-size: var(--quality-font-ui-note);
  font-weight: 500;
  line-height: 1.2;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 120ms ease, border-color 120ms ease;
}

.ghrah-quality-root .q-ui-btn:hover:not(:disabled) {
  border-color: var(--quality-color-border-strong);
  background: var(--quality-color-surface-2);
}

.ghrah-quality-root .q-ui-btn.is-primary {
  border-color: var(--quality-color-action);
  background: var(--quality-color-action);
  color: var(--quality-color-on-action);
}

.ghrah-quality-root .q-ui-btn.is-primary:hover:not(:disabled) {
  border-color: var(--quality-color-action);
  background: var(--quality-color-action);
  filter: brightness(1.08);
}

.ghrah-quality-root .q-ui-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.ghrah-quality-root .q-ui-btn:focus-visible,
.ghrah-quality-root .quality-filter:focus-visible,
.ghrah-quality-root .quality-row:focus-visible,
.ghrah-quality-root .quality-ability-row:focus-visible,
.ghrah-quality-root .quality-skill-row:focus-visible,
.ghrah-quality-root .q-ui-input:focus-visible,
.ghrah-quality-root .q-ui-select:focus-visible,
.ghrah-quality-root .q-ui-icon-btn:focus-visible {
  outline: 2px solid var(--quality-color-action);
  outline-offset: 1px;
}

.ghrah-quality-root .q-ui-input,
.ghrah-quality-root .q-ui-select {
  width: 100%;
  min-width: 0;
  padding: 0.4rem 0.55rem;
  border: 1px solid var(--quality-color-border);
  border-radius: var(--quality-radius-sm);
  background: var(--quality-color-surface);
  color: var(--quality-color-text);
  font-size: var(--quality-font-ui-note);
  line-height: 1.3;
}

.ghrah-quality-root .q-ui-select option {
  background: var(--quality-color-surface);
  color: var(--quality-color-text);
}

.ghrah-quality-root .q-ui-icon-btn {
  display: inline-grid;
  place-items: center;
  width: 1.75rem;
  height: 1.75rem;
  padding: 0;
  border: 0;
  border-radius: var(--quality-radius-sm);
  background: transparent;
  color: var(--quality-color-text-muted);
  font-size: 1rem;
  line-height: 1;
  cursor: pointer;
}

.ghrah-quality-root .q-ui-icon-btn:hover {
  background: var(--quality-color-surface-2);
  color: var(--quality-color-text);
}

/* Minimal BaseModal replacement: fixed overlay inside the quality root. */
.ghrah-quality-root .q-modal-overlay {
  position: fixed;
  inset: 0;
  z-index: 1000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 1rem;
  background: var(--ghrah-ui-color-dialog-overlay, rgb(0 0 0 / 45%));
}

.ghrah-quality-root .q-modal {
  display: flex;
  flex-direction: column;
  width: min(44rem, 100%);
  max-height: min(88vh, 48rem);
  overflow: hidden;
  border: 1px solid var(--quality-color-border-strong);
  border-radius: var(--quality-radius-md);
  background: var(--quality-color-surface);
  color: var(--quality-color-text);
  box-shadow: var(--shadow, 0 24px 60px rgb(0 0 0 / 28%));
}

.ghrah-quality-root .q-modal-header {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.875rem 1rem;
  border-bottom: 1px solid var(--quality-color-border);
}

.ghrah-quality-root .q-modal-title {
  margin: 0;
  font-size: 0.9375rem;
  font-weight: 600;
}

.ghrah-quality-root .q-modal-body {
  flex: 1;
  min-height: 0;
  padding: 1rem;
  overflow-y: auto;
}

.ghrah-quality-root .q-modal-footer {
  display: flex;
  flex: 0 0 auto;
  justify-content: flex-end;
  gap: 0.5rem;
  padding: 0.75rem 1rem;
  border-top: 1px solid var(--quality-color-border);
  background: var(--quality-color-surface-2);
}

/* Standalone selector fallback (manual ability/version/skill + model endpoint). */
.ghrah-quality-root .quality-picker-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 0.25rem;
}

.ghrah-quality-root .quality-picker-toolbar-note {
  margin: 0;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-link-btn {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--quality-color-action);
  font-size: var(--quality-font-ui-eyebrow);
  text-decoration: underline;
  cursor: pointer;
}

.ghrah-quality-root .quality-link-btn:hover {
  filter: brightness(1.12);
}

.ghrah-quality-root .quality-inline-error {
  margin: 0 0 0.5rem;
  padding: 0.5rem 0.625rem;
  border: 1px solid var(--quality-color-danger);
  border-radius: var(--quality-radius-md);
  color: var(--quality-color-danger);
  font-size: var(--quality-font-ui-eyebrow);
  overflow-wrap: anywhere;
}

.ghrah-quality-root .quality-manual {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  margin-top: 0.5rem;
  padding: 0.625rem;
  border: 1px dashed var(--quality-color-border-strong);
  border-radius: var(--quality-radius-md);
  background: var(--quality-color-surface-2);
}

.ghrah-quality-root .quality-manual-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 0.5rem;
}

.ghrah-quality-root .quality-manual label {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  min-width: 0;
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-manual-hint {
  margin: 0;
  color: var(--quality-color-text-subtle);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-dialog-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
}

.ghrah-quality-root .quality-check input {
  accent-color: var(--quality-color-action);
}

.ghrah-quality-root .section-eyebrow {
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-eyebrow);
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

@container (max-width: 760px) {
  .ghrah-quality-root .quality-body {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(8rem, 38%) minmax(0, 1fr);
  }

  .ghrah-quality-root .quality-list {
    border-right: 0;
    border-bottom: 1px solid var(--quality-color-border);
  }

  .ghrah-quality-root .quality-header {
    flex-wrap: wrap;
  }

  .ghrah-quality-root .quality-header-actions {
    flex-wrap: wrap;
  }

  .ghrah-quality-root .quality-kv {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .ghrah-quality-root .quality-verdict {
    flex-wrap: wrap;
  }

  .ghrah-quality-root .quality-verdict-counts {
    margin-left: 0;
  }
}

@container (max-width: 480px) {
  .ghrah-quality-root .quality-kv {
    grid-template-columns: minmax(0, 1fr);
  }

  .ghrah-quality-root .quality-field-row,
  .ghrah-quality-root .quality-manual-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .ghrah-quality-root .quality-item-row {
    flex-direction: column;
    gap: 0.125rem;
  }
}
`;
