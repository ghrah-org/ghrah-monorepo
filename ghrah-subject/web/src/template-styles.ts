export const templateStyles = `
@scope (.templates) {
.templates {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: var(--ghrah-ui-space-4, 1rem);
  color: var(--color-text);
  font-size: var(--font-ui-body);
  overflow-wrap: anywhere;
}

.templates-head,
.templates-detail-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--ghrah-ui-space-3, 0.75rem) var(--ghrah-ui-space-4, 1rem);
}

.templates-heading {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: var(--ghrah-ui-space-1, 0.25rem);
}

.templates-head h2,
.templates-detail-head h3 {
  margin: 0;
  font-size: var(--font-ui-body);
  font-weight: 600;
}

.templates-hint,
.templates-detail-sub {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.templates-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--ghrah-ui-space-2, 0.5rem);
}

.templates-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--ghrah-ui-space-3, 0.75rem) var(--ghrah-ui-space-4, 1rem);
}

.templates-search {
  flex: 1 1 14rem;
  max-inline-size: 33rem;
  min-block-size: 3.125rem;
  padding: 0.4375rem 0.625rem;
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-surface);
  color: var(--color-text);
  font: inherit;
  font-size: var(--font-ui-note);
}

.templates-check {
  display: flex;
  align-items: center;
  gap: 0.375rem;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.templates-alert,
.templates-notice,
.templates-state {
  margin: 0;
  padding: var(--ghrah-ui-space-3, 0.75rem) var(--ghrah-ui-space-4, 1rem);
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-md);
  font-size: var(--font-ui-note);
  line-height: 1.5;
}

.templates-alert {
  border-color: var(--color-danger);
  background: color-mix(in srgb, var(--color-danger) 12%, var(--color-surface));
  color: var(--color-danger);
}

.templates-notice {
  border-color: var(--color-accent);
  background: color-mix(in srgb, var(--color-accent) 10%, var(--color-surface));
  color: var(--color-text);
}

.templates-state {
  background: var(--color-surface);
  color: var(--color-text-muted);
  text-align: center;
}

.templates-grid {
  display: grid;
  margin: 0;
  padding: 0;
  gap: 1.125rem;
  max-inline-size: 64rem;
  grid-template-columns: repeat(auto-fill, minmax(min(23rem, 100%), 1fr));
  list-style: none;
}

.templates-detail {
  display: flex;
  flex-direction: column;
  gap: 0.875rem;
  padding: var(--ghrah-ui-space-4, 1rem);
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
}

.templates-facts {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem 1.5rem;
}

.templates-fact {
  display: flex;
  flex-direction: column;
  gap: 0.125rem;
}

.templates-prompt {
  margin: 0;
  padding: 0.625rem var(--ghrah-ui-space-3, 0.75rem);
  max-height: 14rem;
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-bg);
  font-family: var(--ghrah-ui-font-family-mono, ui-monospace);
  font-size: var(--font-ui-note);
  line-height: 1.5;
  overflow: auto;
  white-space: pre-wrap;
}

.template-card {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 0.625rem;
  padding: clamp(0.875rem, 1.5vw, 1.25rem) clamp(1rem, 1.5vw, 1.5rem);
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  cursor: pointer;
  transition:
    border-color 120ms ease,
    background 120ms ease;
}

.template-card:hover,
.template-card:focus-visible {
  border-color: var(--color-accent);
  outline: none;
}

.template-card.is-selected {
  border-color: var(--color-accent);
  box-shadow: inset 0 0 0 1px var(--color-accent);
}

.template-card.is-archived {
  opacity: 0.72;
}

.template-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--ghrah-ui-space-3, 0.75rem);
}

.template-card-titles {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 0.125rem;
}

.template-card-titles h3 {
  margin: 0;
  overflow: hidden;
  font-size: var(--font-ui-body);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.template-card-identity {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  overflow-wrap: anywhere;
}

.template-card-version {
  flex: none;
  padding: 0.0625rem 0.375rem;
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-sm);
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  font-variant-numeric: tabular-nums;
}

.template-card-badges {
  display: flex;
  flex-wrap: wrap;
  gap: var(--ghrah-ui-space-1, 0.25rem);
  min-height: 1.25rem;
}

.template-card-badge {
  padding: 0 0.375rem;
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-sm);
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  line-height: 1.5;
}

.template-card-badge.is-accent {
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.template-card-meta {
  display: flex;
  flex-wrap: wrap;
  margin: 0;
  gap: var(--ghrah-ui-space-1, 0.25rem) 0.875rem;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.template-card-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.375rem;
  padding-top: 0.125rem;
}

.template-form {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: var(--ghrah-ui-space-4, 1rem);
  overflow-wrap: anywhere;
}

.template-form-group {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 0.625rem;
  margin: 0;
  padding: 0;
  border: 0;
}

.template-option-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(11rem, 100%), 1fr));
  gap: 0.75rem;
}
.template-form-group legend {
  margin-bottom: 0.125rem;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  font-weight: 600;
}

.template-form-field {
  display: flex;
  flex-direction: column;
  gap: var(--ghrah-ui-space-1, 0.25rem);
  font-size: var(--font-ui-note);
}

.template-form-field small,
.template-form-hint {
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  line-height: 1.4;
}

.template-form-field select,
.template-form-field input,
.template-form-field textarea {
  padding: var(--ghrah-ui-space-2, 0.5rem);
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-surface);
  color: var(--color-text);
  font: inherit;
}

.template-form-field textarea {
  min-height: 16rem;
  resize: vertical;
}

.template-form-check {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--ghrah-ui-space-2, 0.5rem);
  font-size: var(--font-ui-note);
}

.template-ability-group {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--ghrah-ui-space-2, 0.5rem);
  padding: var(--ghrah-ui-space-3, 0.75rem);
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-surface-2);
}

.template-ability-group .template-form-check input {
  flex: none;
  margin: 0;
}

.template-ability-group .template-form-check {
  min-inline-size: 0;
  overflow-wrap: anywhere;
}

.template-ability-group h4 {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  font-weight: 600;
}

.template-form-hint {
  margin: 0;
}

:scope {
  --color-text: var(--ghrah-ui-color-text, light-dark(#272b38, #eef0f5));
  --color-text-muted: var(--ghrah-ui-color-text-muted, light-dark(#626c7e, #a4aab6));
  --color-text-subtle: var(--color-text-muted);
  --color-border: var(--ghrah-ui-color-border, light-dark(#dfe3ea, #343943));
  --color-border-strong: var(--ghrah-ui-color-border-strong, var(--color-border));
  --color-accent: var(--ghrah-ui-color-focus, light-dark(#3d718a, #86b8c5));
  --color-surface: var(--ghrah-ui-color-surface, light-dark(#fff, #1d211f));
  --color-surface-2: var(--ghrah-ui-color-field, light-dark(#fff, #21262e));
  --color-danger: var(--ghrah-ui-color-danger, light-dark(#b53e3e, #eca59a));
  --color-warn: light-dark(#925c23, #d0ab76);
  --font-ui-body: var(--ghrah-ui-font-size-body, 0.875rem);
  --font-ui-note: var(--ghrah-ui-font-size-secondary, 0.8125rem);
  --radius-sm: var(--ghrah-ui-radius-sm, 0.25rem);
  --radius-md: var(--ghrah-ui-radius-md, 0.5rem);
  color-scheme: var(--ghrah-ui-color-scheme, light dark);
  color: var(--color-text);
  font: var(--ghrah-ui-font-size-body, 0.875rem) / var(--ghrah-ui-line-height-body, 1.4)
    var(--ghrah-ui-font-family, system-ui, "PingFang SC", "Microsoft YaHei", sans-serif);
  max-inline-size: 76rem;
}
.templates-list { display: grid; gap: var(--ghrah-ui-space-4, 1rem); }
:where(button, input, select, textarea) {
  box-sizing: border-box;
  max-inline-size: 100%;
  color: inherit;
  font: inherit;
}
:scope button {
  padding: var(--ghrah-ui-space-text-3, 0.375em) var(--ghrah-ui-space-text-6, 0.75em);
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--ghrah-ui-color-selected, light-dark(#e2e8f3, #1d211f));
  cursor: pointer;
}
:scope button:disabled { opacity: 0.55; cursor: default; }
:scope button.template-primary { background: var(--ghrah-ui-color-accent, var(--color-text)); color: var(--ghrah-ui-color-on-accent, light-dark(#f4f6f9, #181d22)); font-weight: 650; }
:scope button.template-card-open { display: inline; padding: 0; border: 0; background: transparent; font-weight: 700; text-align: start; }
:scope button.template-card-open:hover { text-decoration: underline; }
.templates-detail :where(p, ul, pre, h4, dd, dl) { margin: 0; }
.templates-prompt { white-space: pre-wrap; }
.template-editor {
  display: grid;
  gap: var(--ghrah-ui-space-3, 0.75rem);
  max-inline-size: 53rem;
  padding: clamp(0.625rem, 2vw, 1.25rem);
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
}
.template-editor h2 { font-size: var(--ghrah-ui-font-size-section-title, 1rem); margin: 0; }
.template-form { min-inline-size: 0; }
.template-form-group { min-inline-size: 0; }
.template-form-field :where(input, select, textarea) {
  inline-size: 100%;
  min-inline-size: 0;
  background: var(--color-surface-2);
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-sm);
  padding: var(--ghrah-ui-space-text-3, 0.375em) var(--ghrah-ui-space-text-4, 0.5em);
}
.template-choice-tools, .template-selected li { display: flex; flex-wrap: wrap; align-items: center; gap: var(--ghrah-ui-space-text-4, 0.5em); }
.template-choice-tools input { flex: 1 1 10rem; background: var(--color-surface-2); border: var(--ghrah-ui-border-width, 1px) solid var(--color-border); padding: var(--ghrah-ui-space-text-3, 0.375em); }
.template-selected { margin: 0; padding: 0; list-style: none; display: grid; gap: var(--ghrah-ui-space-1, 0.25rem); }
.template-choice-list { display: grid; gap: var(--ghrah-ui-space-1, 0.25rem); max-block-size: 19rem; overflow: auto; }
.template-choice-list details { padding: 0.375rem; border: var(--ghrah-ui-border-width, 1px) solid var(--color-border); }
.template-choice-list summary { cursor: pointer; }

.template-dialog-scrim,
.template-confirm {
  position: fixed;
  inset: 0;
  display: grid;
  place-items: center;
  background: var(--ghrah-ui-color-dialog-overlay, rgb(0 0 0 / 54%));
  overflow: hidden;
}
.template-dialog-scrim {
  z-index: 95;
  padding: clamp(0.5rem, 3vw, 2rem);
}
.template-confirm { z-index: 96; padding: var(--ghrah-ui-space-4, 1rem); }
.template-confirm > section {
  box-sizing: border-box;
  inline-size: min(24rem, 100%);
  padding: 1.25rem;
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--ghrah-ui-radius-lg, 0.75rem);
  background: var(--color-surface);
}
.template-confirm h2 { margin: 0; font-size: var(--ghrah-ui-font-size-section-title, 1rem); }
.template-confirm p { margin: var(--ghrah-ui-space-3, 0.75rem) 0; color: var(--color-text-muted); }
.template-confirm > section div {
  display: flex;
  justify-content: flex-end;
  gap: var(--ghrah-ui-space-2, 0.5rem);
}
.template-dialog-scrim > section.template-editor {
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  inline-size: min(58rem, 100%);
  max-block-size: min(90vh, 100%);
  margin: 0;
  padding: 0;
  overflow: hidden;
}
.template-dialog-head {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: var(--ghrah-ui-space-2, 0.5rem);
  padding: var(--ghrah-ui-space-4, 1rem) clamp(1rem, 2vw, 1.5rem);
  border-block-end: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
}
.template-dialog-head h2 { margin: 0; font-size: var(--ghrah-ui-font-size-section-title, 1rem); }
.template-dialog-close {
  padding: 0.125rem 0.5rem;
  border: 0;
  background: transparent;
  color: var(--color-text-muted);
  font-size: 1.25rem;
  line-height: 1;
}
.template-dialog-scrim > section.template-editor form {
  display: flex;
  min-block-size: 0;
  flex: 1;
  flex-direction: column;
  gap: var(--ghrah-ui-space-4, 1rem);
  padding: var(--ghrah-ui-space-4, 1rem) clamp(1rem, 2vw, 1.5rem) 0;
  overflow: auto;
}
.template-form-intro {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  line-height: 1.5;
}
.template-form-actions {
  position: sticky;
  inset-block-end: 0;
  align-items: center;
  margin: 0 calc(clamp(1rem, 2vw, 1.5rem) * -1);
  padding: var(--ghrah-ui-space-3, 0.75rem) clamp(1rem, 2vw, 1.5rem);
  border-block-start: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  background: var(--color-surface);
}
.template-form-package {
  display: flex;
  flex-direction: column;
  gap: var(--ghrah-ui-space-2, 0.5rem);
  padding: var(--ghrah-ui-space-3, 0.75rem);
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-surface-2);
}
.template-package-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: var(--ghrah-ui-space-2, 0.5rem) var(--ghrah-ui-space-3, 0.75rem);
}
.template-package-head .template-form-field { flex: 1 1 14rem; }
.template-package-remove { margin-inline-start: auto; }
.template-form-ops {
  display: flex;
  flex-wrap: wrap;
  gap: 0.375rem 0.75rem;
}
.template-form-ops-title {
  flex-basis: 100%;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}
.template-bindings {
  padding: var(--ghrah-ui-space-2, 0.5rem) var(--ghrah-ui-space-3, 0.75rem);
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius: var(--radius-sm);
}
.template-bindings summary { cursor: pointer; }

.template-members-field { gap: 0.75rem; }
.template-package-list { display: grid; gap: 0.5rem; max-block-size: 32rem; overflow: auto; padding: 0.125rem; }
.template-package-card { display: flex; flex-direction: column; gap: 0.625rem; min-inline-size: 0; padding: 0.625rem 0.75rem; border: 1px solid var(--color-border); border-radius: var(--radius-md); background: var(--color-surface); }
.template-package-card.is-open { border-color: var(--color-accent); }
.template-package-card.is-unavailable { border-color: var(--color-warn); }
.template-package-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem 0.75rem; min-inline-size: 0; }
.template-package-whole { display: inline-flex; align-items: center; gap: 0.375rem; flex: none; font-size: var(--font-ui-note); white-space: nowrap; }
.template-package-toggle, button.template-package-toggle, .template-package-toggle:hover { display: inline-flex; flex: 1 1 12rem; align-items: center; flex-wrap: wrap; gap: 0.25rem 0.5rem; min-inline-size: 0; padding: 0.25rem 0.375rem !important; border: 0 !important; background: transparent !important; color: var(--color-text) !important; text-align: start; box-shadow: none !important; justify-self: auto; }
.template-package-toggle:hover { background: var(--color-surface-2) !important; }
.template-package-title { font-weight: 650; }
.template-package-identity { color: var(--color-text-muted); font-size: var(--font-ui-note); overflow-wrap: anywhere; }
.template-package-version { flex: 0 1 10rem; min-inline-size: 5rem; max-inline-size: 100%; padding: 0.25rem 0.375rem !important; border: 1px solid var(--color-border); border-radius: var(--radius-sm); background: var(--color-surface-2); color: var(--color-text); font-size: var(--font-ui-note); }
.template-package-version.is-missing { color: var(--color-warn); border: 1px dashed var(--color-warn); border-radius: var(--radius-sm); padding: 0.25rem 0.375rem; font-size: var(--font-ui-note); }
.template-package-count { color: var(--color-accent); font-size: var(--font-ui-note); font-variant-numeric: tabular-nums; white-space: nowrap; }
.template-package-problem { margin: 0; padding: 0.375rem 0.5rem; border-inline-start: 3px solid var(--color-warn); border-radius: var(--radius-sm); background: color-mix(in srgb, var(--color-warn) 10%, var(--color-surface)); color: var(--color-warn); font-size: var(--font-ui-note); }
.template-package-detail { display: grid; gap: 0.5rem; padding-block-start: 0.5rem; border-block-start: 1px solid var(--color-border); }
.template-package-members { display: grid; gap: 0.25rem; }
.template-package-members h4 { margin: 0; color: var(--color-text-muted); font-size: var(--font-ui-note); }
.template-member-row { display: grid; grid-template-columns: auto minmax(5rem, auto) auto minmax(0, 1fr); align-items: center; gap: 0.25rem 0.5rem; padding: 0.375rem 0.5rem; border: 1px solid transparent; border-radius: var(--radius-sm); cursor: pointer; }
.template-member-row:hover { background: var(--color-surface-2); border-color: var(--color-border); }
.template-member-row.is-selected { background: color-mix(in srgb, var(--color-accent) 10%, var(--color-surface)); border-color: color-mix(in srgb, var(--color-accent) 45%, var(--color-border)); }
.template-member-row.is-disabled { opacity: 0.65; cursor: default; }
.template-member-key { font-family: var(--ghrah-ui-font-family-mono, ui-monospace); font-size: var(--font-ui-note); overflow-wrap: anywhere; }
.template-member-description { color: var(--color-text-muted); font-size: var(--font-ui-note); overflow-wrap: anywhere; }
.template-directory-error { color: var(--color-warn); }
.template-selected { display: grid; gap: 0.5rem; padding: 0.625rem 0.75rem; border: 1px solid var(--color-border); border-radius: var(--radius-md); background: var(--color-surface-2); }
.template-selected h4 { margin: 0; font-size: var(--font-ui-note); color: var(--color-text-muted); }
.template-selected-group { display: grid; gap: 0.25rem; }
.template-selected-group h5 { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; margin: 0; font-size: var(--font-ui-note); }
.template-selected-group ul { display: grid; gap: 0.125rem; }
.template-selected-group li { display: flex; flex-wrap: wrap; align-items: center; gap: 0.375rem; }
.template-selected-group li button { margin-inline-start: auto; padding: 0.125rem 0.5rem !important; }
.template-card-badge { display: inline-flex; align-items: center; flex: none; padding: 0.0625rem 0.375rem; border: 1px solid var(--color-border); border-radius: 999px; background: var(--color-surface-2); color: var(--color-text-muted); font-size: 0.6875rem; line-height: 1.4; white-space: nowrap; }
.template-package-version-field { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 0.25rem 0.375rem; flex: 0 1 18rem; min-inline-size: 0; font-size: var(--font-ui-note); }
.template-package-version-field small { flex-basis: 100%; color: var(--color-text-muted); font-size: 0.6875rem; }
.template-package-version.is-readonly { flex: 0 1 auto; border-style: dashed; color: var(--color-text-muted); overflow-wrap: anywhere; }
.template-package-card.is-unavailable .template-member-row { opacity: 0.62; }
.template-package-whole-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 0.375rem 0.75rem; }
.template-package-whole { flex: 1 1 18rem; white-space: normal; line-height: 1.45; cursor: pointer; }
.template-package-remove { margin-inline-start: 0; padding: 0.2rem 0.5rem !important; font-size: var(--font-ui-note); }
.template-choice-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; }
.template-choice-tools input[type="search"] { flex: 1 1 12rem; min-inline-size: 0; }
.template-add-package { flex: none; }
.template-add-picker { display: grid; gap: 0.5rem; padding: 0.625rem; border: 1px solid var(--color-accent); border-radius: var(--radius-md); background: var(--color-surface-2); }
.template-add-picker > input[type="search"] { inline-size: 100%; box-sizing: border-box; }
.template-add-results { display: grid; gap: 0.25rem; max-block-size: 15rem; overflow: auto; }
.template-add-results button { display: flex; flex-wrap: wrap; align-items: center; gap: 0.25rem 0.5rem; justify-content: flex-start; text-align: start; }
.template-add-cancel { justify-self: start; }
.template-selected ul { margin: 0; padding: 0; list-style: none; }
.template-version-confirm { position: fixed; inset: 0; z-index: 80; display: grid; place-items: center; padding: 1rem; background: rgb(15 23 42 / 40%); }
.template-version-confirm section { display: grid; gap: 0.75rem; inline-size: min(32rem, 100%); box-sizing: border-box; padding: 1rem; border: 1px solid var(--color-border); border-radius: var(--radius-md); background: var(--color-surface); box-shadow: 0 18px 50px rgb(0 0 0 / 25%); }
.template-version-confirm h3 { margin: 0; font-size: 1rem; }
.template-version-confirm p { margin: 0; line-height: 1.55; }
.template-version-confirm section > div { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 0.5rem; }
.template-snapshot-group { display: grid; gap: 0.375rem; padding: 0.5rem; border: 1px solid var(--color-border); border-radius: var(--radius-sm); }
.template-snapshot-group h4 { margin: 0; font-size: var(--font-ui-note); }
.template-snapshot-member { display: grid; gap: 0.25rem; }
@media (max-width: 40rem) {
  .template-member-row { grid-template-columns: auto minmax(0, 1fr) auto; }
  .template-member-description { grid-column: 2 / -1; }
  .template-package-count { flex-basis: 100%; }
}
}
`;
