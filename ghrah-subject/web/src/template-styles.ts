export const templateStyles = `
@scope (.templates) {
.templates {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 1rem;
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
  gap: 0.75rem 1rem;
}

.templates-heading {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 0.25rem;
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
  gap: 0.5rem;
}

.templates-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.75rem 1rem;
}

.templates-search {
  flex: 1 1 14rem;
  max-inline-size: 33rem;
  min-block-size: 3.125rem;
  padding: 0.4375rem 0.625rem;
  border: 1px solid var(--color-border);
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
  padding: 0.75rem 1rem;
  border: 1px solid var(--color-border);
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
  padding: 1rem;
  border: 1px solid var(--color-border);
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
  padding: 0.625rem 0.75rem;
  max-height: 14rem;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-bg);
  font-family: var(--font-mono, ui-monospace);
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
  border: 1px solid var(--color-border);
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
  gap: 0.75rem;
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
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  font-variant-numeric: tabular-nums;
}

.template-card-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem;
  min-height: 1.25rem;
}

.template-card-badge {
  padding: 0 0.375rem;
  border: 1px solid var(--color-border);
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
  gap: 0.25rem 0.875rem;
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
  gap: 1rem;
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

.template-form-group legend {
  margin-bottom: 0.125rem;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  font-weight: 600;
}

.template-form-field {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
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
  padding: 0.5rem;
  border: 1px solid var(--color-border);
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
  align-items: center;
  gap: 0.5rem;
  font-size: var(--font-ui-note);
}

.template-form-hint {
  margin: 0;
}

:scope {
  --color-text: var(--settings-text);
  --color-text-muted: var(--settings-muted);
  --color-text-subtle: var(--settings-muted);
  --color-border: var(--settings-border);
  --color-border-strong: var(--settings-border);
  --color-accent: var(--settings-focus);
  --color-surface: var(--settings-card);
  --color-surface-2: var(--settings-toolbar);
  --color-danger: #b53e3e;
  --color-warn: #925c23;
  --font-ui-body: clamp(1rem, 1.25vw, 1.25rem);
  --font-ui-note: clamp(0.875rem, 1.1vw, 1.0625rem);
  --font-ui-code: 0.8125rem;
  --radius-sm: 0.25rem;
  --radius-md: 0.5rem;
  max-inline-size: 76rem;
}
.templates-list { display: grid; gap: clamp(0.875rem, 1.25vw, 1.25rem); }
:where(button, input, select, textarea) {
  box-sizing: border-box;
  max-inline-size: 100%;
  color: inherit;
  font: inherit;
}
:scope button {
  padding: 0.35rem 0.625rem;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--settings-active);
  cursor: pointer;
}
:scope button:disabled { opacity: 0.55; cursor: default; }
:scope button.template-primary { background: var(--settings-text); color: var(--settings-bg); font-weight: 650; }
:scope button.template-card-open { display: inline; padding: 0; border: 0; background: transparent; font-weight: 700; text-align: start; }
:scope button.template-card-open:hover { text-decoration: underline; }
.templates-detail :where(p, ul, pre, h4, dd, dl) { margin: 0; }
.templates-prompt { white-space: pre-wrap; }
.template-editor {
  display: grid;
  gap: 0.75rem;
  max-inline-size: 53rem;
  padding: clamp(0.625rem, 2vw, 1.25rem);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
}
.template-editor h2 { font-size: 1.125rem; margin: 0; }
.template-form { min-inline-size: 0; }
.template-form-group { min-inline-size: 0; }
.template-form-field :where(input, select, textarea) {
  inline-size: 100%;
  min-inline-size: 0;
  background: var(--settings-toolbar);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  padding: 0.375rem 0.5rem;
}
.template-choice-tools, .template-selected li { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; }
.template-choice-tools input { flex: 1 1 10rem; background: var(--settings-toolbar); border: 1px solid var(--color-border); padding: 0.375rem; }
.template-selected { margin: 0; padding: 0; list-style: none; display: grid; gap: 0.25rem; }
.template-choice-list { display: grid; gap: 0.25rem; max-block-size: 19rem; overflow: auto; }
.template-choice-list details { padding: 0.375rem; border: 1px solid var(--color-border); }
.template-choice-list summary { cursor: pointer; }
@media (prefers-color-scheme: dark) {
  :scope { --color-danger: #eca59a; --color-warn: #d0ab76; }
}
}
`;
