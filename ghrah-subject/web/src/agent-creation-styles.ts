/** 「创建 Agent 实例」专属样式。所有选择器限定在 .project-agent-create 下，避免影响模板编辑器等其他构件。 */
export const agentCreationStyles = `
.subject-project .project-agent-create {
  display: grid;
  gap: 1rem;
  min-inline-size: 0;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--project-text);
}
.subject-project .project-agent-create :where(h4, h5, p) { margin: 0; }
.subject-project .project-agent-create .agent-builder-hero {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 0.875rem 1.5rem;
  padding: 1.25rem 1.375rem;
  border: var(--project-border-width) solid color-mix(in srgb, var(--project-highlight) 26%, var(--project-border));
  border-radius: var(--project-radius-lg);
  background:
    radial-gradient(circle at 92% -30%, color-mix(in srgb, var(--project-highlight) 22%, transparent) 0, transparent 46%),
    linear-gradient(135deg, color-mix(in srgb, var(--project-highlight) 9%, var(--project-surface)) 0%, var(--project-surface) 58%);
  box-shadow: 0 1px 2px rgb(15 23 42 / 5%);
}
.subject-project .project-agent-create .agent-builder-hero-copy {
  display: grid;
  gap: 0.3rem;
  max-inline-size: 42rem;
  min-inline-size: 0;
}
.subject-project .project-agent-create .agent-builder-eyebrow {
  color: var(--project-highlight);
  font-size: 0.6875rem;
  font-weight: 750;
  letter-spacing: 0.13em;
  line-height: 1.4;
}
.subject-project .project-agent-create .agent-builder-hero-copy h4 {
  color: var(--project-text);
  font-size: 1.25rem;
  font-weight: 700;
  letter-spacing: -0.015em;
  line-height: 1.3;
}
.subject-project .project-agent-create .agent-builder-hero-copy p {
  color: var(--project-muted);
  font-size: 0.8125rem;
  line-height: 1.65;
}
.subject-project .project-agent-create .agent-builder-hero-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 0.375rem;
}
.subject-project .project-agent-create .agent-builder-hero-badges > span {
  display: inline-flex;
  align-items: center;
  padding: 0.25rem 0.6rem;
  border: var(--project-border-width) solid color-mix(in srgb, var(--project-highlight) 24%, var(--project-border));
  border-radius: 999px;
  background: color-mix(in srgb, var(--project-surface) 68%, transparent);
  color: color-mix(in srgb, var(--project-highlight) 82%, var(--project-text));
  font-size: 0.75rem;
  font-weight: 600;
  line-height: 1.45;
  white-space: nowrap;
}
.subject-project .project-agent-create > .project-notice,
.subject-project .project-agent-create > p {
  margin: 0;
  padding: 0.625rem 0.875rem;
  border-radius: var(--project-radius-md);
  background: color-mix(in srgb, var(--project-danger) 8%, var(--project-surface));
  color: var(--project-danger);
  font-size: 0.8125rem;
  line-height: 1.55;
}
.subject-project .project-agent-create .agent-builder-form {
  display: grid;
  gap: 1rem;
  inline-size: 100%;
  min-inline-size: 0;
}
.subject-project .project-agent-create .agent-builder-card {
  display: grid;
  gap: 1rem;
  min-inline-size: 0;
  padding: 1.125rem 1.25rem;
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-lg);
  background: var(--project-surface);
  box-shadow: 0 1px 2px rgb(15 23 42 / 4%);
}
.subject-project .project-agent-create .agent-builder-section-head {
  display: flex;
  align-items: flex-start;
  gap: 0.75rem;
  min-inline-size: 0;
}
.subject-project .project-agent-create .agent-builder-step {
  display: grid;
  flex: none;
  place-items: center;
  inline-size: 2rem;
  block-size: 2rem;
  border-radius: 0.625rem;
  background: color-mix(in srgb, var(--project-highlight) 11%, var(--project-surface));
  color: var(--project-highlight);
  font-size: 0.75rem;
  font-weight: 750;
  font-variant-numeric: tabular-nums;
  line-height: 1;
}
.subject-project .project-agent-create .agent-builder-section-title {
  display: grid;
  gap: 0.15rem;
  min-inline-size: 0;
}
.subject-project .project-agent-create .agent-builder-section-title h4 {
  color: var(--project-text);
  font-size: 0.9375rem;
  font-weight: 700;
  line-height: 1.4;
}
.subject-project .project-agent-create .agent-builder-section-title p {
  color: var(--project-muted);
  font-size: 0.75rem;
  line-height: 1.6;
}
.subject-project .project-agent-create .agent-builder-source-grid,
.subject-project .project-agent-create .agent-builder-info-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 1rem;
  min-inline-size: 0;
}
.subject-project .project-agent-create .agent-builder-field {
  display: grid;
  gap: 0.375rem;
  min-inline-size: 0;
  color: var(--project-muted);
  font-size: 0.75rem;
  font-weight: 600;
  line-height: 1.45;
}
.subject-project .project-agent-create .agent-builder-field > span { color: var(--project-muted); }
.subject-project .project-agent-create .agent-builder-field :is(select, input) {
  box-sizing: border-box;
  inline-size: 100%;
  min-inline-size: 0;
  min-block-size: 2.375rem;
  margin: 0;
  padding: 0.5rem 0.75rem;
  border: var(--project-border-width) solid var(--project-border-strong);
  border-radius: var(--project-radius-md);
  background: var(--project-field);
  color: var(--project-text);
  font: inherit;
  font-size: 0.8125rem;
  font-weight: 500;
  line-height: 1.4;
  transition: border-color 120ms ease, box-shadow 120ms ease, background-color 120ms ease;
}
.subject-project .project-agent-create .agent-builder-field input::placeholder { color: color-mix(in srgb, var(--project-muted) 70%, transparent); }
.subject-project .project-agent-create .agent-builder-field :is(select, input):hover:enabled { border-color: color-mix(in srgb, var(--project-highlight) 42%, var(--project-border-strong)); }
.subject-project .project-agent-create .agent-builder-field :is(select, input):focus-visible {
  outline: 2px solid var(--project-focus);
  outline-offset: 1px;
  border-color: var(--project-highlight);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--project-highlight) 13%, transparent);
}
.subject-project .project-agent-create .agent-builder-field :is(select, input):disabled { cursor: not-allowed; opacity: 0.56; }
.subject-project .project-agent-create .agent-builder-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.subject-project .project-agent-create .agent-builder-metric {
  display: inline-flex;
  align-items: baseline;
  gap: 0.25rem;
  padding: 0.3rem 0.625rem;
  border: var(--project-border-width) solid var(--project-border);
  border-radius: 999px;
  background: var(--project-field);
  color: var(--project-muted);
  font-size: 0.75rem;
  font-weight: 500;
  line-height: 1.45;
  white-space: nowrap;
}
.subject-project .project-agent-create .agent-builder-metric strong {
  color: var(--project-text);
  font-size: 0.8125rem;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}
.subject-project .project-agent-create .agent-builder-metric.is-accent {
  border-color: color-mix(in srgb, var(--project-highlight) 28%, var(--project-border));
  background: color-mix(in srgb, var(--project-highlight) 9%, var(--project-surface));
  color: color-mix(in srgb, var(--project-highlight) 78%, var(--project-text));
}
.subject-project .project-agent-create .agent-builder-metric.is-accent strong { color: var(--project-highlight); }
.subject-project .project-agent-create .agent-builder-empty {
  display: grid;
  place-items: center;
  padding: 1.5rem 1rem;
  border: var(--project-border-width) dashed var(--project-border-strong);
  border-radius: var(--project-radius-md);
  background: color-mix(in srgb, var(--project-field) 48%, transparent);
  color: var(--project-muted);
  font-size: 0.8125rem;
  text-align: center;
}
.subject-project .project-agent-create .agent-builder-package-list {
  display: grid;
  gap: 0.75rem;
  min-inline-size: 0;
}
.subject-project .project-agent-create .agent-builder-package {
  display: block;
  min-inline-size: 0;
  margin: 0;
  padding: 0;
  overflow: hidden;
  border: var(--project-border-width) solid var(--project-border);
  border-radius: 0.75rem;
  background: var(--project-surface);
}
.subject-project .project-agent-create .agent-builder-package-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.75rem 0.9375rem;
  border-block-end: var(--project-border-width) solid var(--project-border);
  background: color-mix(in srgb, var(--project-field) 72%, var(--project-surface));
}
.subject-project .project-agent-create .agent-builder-package-title {
  display: flex;
  align-items: center;
  gap: 0.625rem;
  min-inline-size: 0;
}
.subject-project .project-agent-create .agent-builder-package-mark {
  display: grid;
  flex: none;
  place-items: center;
  inline-size: 2rem;
  block-size: 2rem;
  border-radius: 0.5625rem;
  background: color-mix(in srgb, var(--project-highlight) 14%, var(--project-surface));
  color: var(--project-highlight);
  font-size: 0.75rem;
  font-weight: 750;
  line-height: 1;
}
.subject-project .project-agent-create .agent-builder-package-mark.is-external {
  background: color-mix(in srgb, #0d9488 13%, var(--project-surface));
  color: color-mix(in srgb, #0d9488 72%, var(--project-text));
}
.subject-project .project-agent-create .agent-builder-package-identity {
  display: grid;
  gap: 0.25rem;
  min-inline-size: 0;
}
.subject-project .project-agent-create .agent-builder-package-identity h5 {
  color: var(--project-text);
  font-size: 0.8125rem;
  font-weight: 700;
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.subject-project .project-agent-create .agent-builder-package-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.375rem;
}
.subject-project .project-agent-create .agent-builder-chip {
  display: inline-flex;
  align-items: center;
  padding: 0.05rem 0.4rem;
  border: var(--project-border-width) solid var(--project-border);
  border-radius: 999px;
  background: var(--project-surface);
  color: var(--project-muted);
  font-size: 0.6875rem;
  font-weight: 600;
  line-height: 1.55;
  white-space: nowrap;
}
.subject-project .project-agent-create .agent-builder-chip.is-kernel {
  border-color: color-mix(in srgb, var(--project-highlight) 30%, var(--project-border));
  background: color-mix(in srgb, var(--project-highlight) 8%, var(--project-surface));
  color: var(--project-highlight);
}
.subject-project .project-agent-create .agent-builder-chip.is-external {
  border-color: color-mix(in srgb, #0d9488 30%, var(--project-border));
  background: color-mix(in srgb, #0d9488 7%, var(--project-surface));
  color: color-mix(in srgb, #0d9488 66%, var(--project-text));
}
.subject-project .project-agent-create .agent-builder-chip.is-version {
  color: var(--project-text);
  font-variant-numeric: tabular-nums;
}
.subject-project .project-agent-create .agent-builder-package-count {
  color: var(--project-muted);
  font-size: 0.6875rem;
  font-weight: 500;
  line-height: 1.55;
  white-space: nowrap;
}
.subject-project .project-agent-create .agent-builder-member-list { display: grid; min-inline-size: 0; }
.subject-project .project-agent-create .agent-builder-member {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(11rem, 14rem);
  align-items: center;
  gap: 0.5rem 1rem;
  min-inline-size: 0;
  padding: 0.6875rem 0.9375rem;
  border-block-start: var(--project-border-width) solid color-mix(in srgb, var(--project-border) 72%, transparent);
  background: var(--project-surface);
  transition: background-color 120ms ease;
}
.subject-project .project-agent-create .agent-builder-member:first-child { border-block-start: 0; }
.subject-project .project-agent-create .agent-builder-member:hover {
  background: color-mix(in srgb, var(--project-highlight) 4%, var(--project-surface));
}
.subject-project .project-agent-create .agent-builder-member.is-selected {
  background: color-mix(in srgb, var(--project-highlight) 3.5%, var(--project-surface));
}
.subject-project .project-agent-create .agent-builder-member:not(:has(.agent-builder-alias)) {
  grid-template-columns: minmax(0, 1fr);
}
.subject-project .project-agent-create .agent-builder-member-main {
  display: flex;
  align-items: center;
  gap: 0.625rem;
  min-inline-size: 0;
  color: var(--project-text);
  cursor: pointer;
}
.subject-project .project-agent-create .agent-builder-member-main input[type=checkbox] {
  flex: none;
  inline-size: 1rem;
  block-size: 1rem;
  margin: 0;
  padding: 0;
  accent-color: var(--project-highlight);
  cursor: pointer;
}
.subject-project .project-agent-create .agent-builder-member-main input[type=checkbox]:focus-visible {
  outline: 2px solid var(--project-focus);
  outline-offset: 2px;
}
.subject-project .project-agent-create .agent-builder-member-main input[type=checkbox]:disabled { cursor: not-allowed; }
.subject-project .project-agent-create .agent-builder-member-copy {
  display: grid;
  gap: 0.2rem;
  min-inline-size: 0;
}
.subject-project .project-agent-create .agent-builder-member-name {
  color: var(--project-text);
  font-family: ui-monospace, "SFMono-Regular", "Cascadia Code", Consolas, monospace;
  font-size: 0.8125rem;
  font-weight: 600;
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.subject-project .project-agent-create .agent-builder-member-meta {
  display: flex;
  align-items: center;
  gap: 0.375rem;
  color: var(--project-muted);
  font-size: 0.6875rem;
  font-variant-numeric: tabular-nums;
  line-height: 1.45;
}
.subject-project .project-agent-create .agent-builder-kind {
  display: inline-flex;
  align-items: center;
  padding: 0.03rem 0.375rem;
  border-radius: 0.3125rem;
  background: color-mix(in srgb, var(--project-highlight) 9%, var(--project-field));
  color: color-mix(in srgb, var(--project-highlight) 80%, var(--project-text));
  font-size: 0.6875rem;
  font-weight: 600;
}
.subject-project .project-agent-create .agent-builder-kind.is-skill {
  background: color-mix(in srgb, #16a34a 10%, var(--project-field));
  color: color-mix(in srgb, #15803d 68%, var(--project-text));
}
.subject-project .project-agent-create .agent-builder-kind.is-mcp {
  background: color-mix(in srgb, #d97706 11%, var(--project-field));
  color: color-mix(in srgb, #b45309 68%, var(--project-text));
}
.subject-project .project-agent-create .agent-builder-alias {
  display: grid;
  gap: 0.25rem;
  min-inline-size: 0;
  color: var(--project-muted);
  font-size: 0.6875rem;
  font-weight: 600;
  line-height: 1.45;
}
.subject-project .project-agent-create .agent-builder-alias-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.subject-project .project-agent-create .agent-builder-alias input {
  box-sizing: border-box;
  inline-size: 100%;
  min-inline-size: 0;
  min-block-size: 2rem;
  margin: 0;
  padding: 0.375rem 0.625rem;
  border: var(--project-border-width) solid var(--project-border-strong);
  border-radius: var(--project-radius-md);
  background: var(--project-surface);
  color: var(--project-text);
  font-family: ui-monospace, "SFMono-Regular", "Cascadia Code", Consolas, monospace;
  font-size: 0.8125rem;
  font-weight: 500;
  line-height: 1.4;
  transition: border-color 120ms ease, box-shadow 120ms ease;
}
.subject-project .project-agent-create .agent-builder-alias input:hover:enabled {
  border-color: color-mix(in srgb, var(--project-highlight) 42%, var(--project-border-strong));
}
.subject-project .project-agent-create .agent-builder-alias input:focus-visible {
  outline: 2px solid var(--project-focus);
  outline-offset: 1px;
  border-color: var(--project-highlight);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--project-highlight) 13%, transparent);
}
.subject-project .project-agent-create .agent-builder-alias input:disabled { cursor: not-allowed; opacity: 0.56; }
.subject-project .project-agent-create .agent-builder-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem 1rem;
  padding-block: 0.125rem 0.25rem;
}
.subject-project .project-agent-create .agent-builder-footnote {
  margin: 0;
  color: var(--project-muted);
  font-size: 0.75rem;
  line-height: 1.55;
}
.subject-project .project-agent-create .agent-builder-actions {
  display: flex;
  align-items: center;
  gap: 0.625rem;
  margin-inline-start: auto;
}
.subject-project .project-agent-create button.agent-builder-cancel,
.subject-project .project-agent-create button.agent-builder-submit {
  box-sizing: border-box;
  min-block-size: 2.375rem;
  margin: 0;
  padding: 0.5rem 1.1rem;
  border-radius: var(--project-radius-md);
  font: inherit;
  font-size: 0.8125rem;
  font-weight: 650;
  line-height: 1.4;
  cursor: pointer;
  transition: background-color 120ms ease, border-color 120ms ease, box-shadow 120ms ease, transform 120ms ease;
}
.subject-project .project-agent-create button.agent-builder-cancel {
  border: var(--project-border-width) solid var(--project-border-strong);
  background: var(--project-surface);
  color: var(--project-text);
}
.subject-project .project-agent-create button.agent-builder-cancel:hover:enabled { background: var(--project-hover); }
.subject-project .project-agent-create button.agent-builder-submit {
  min-inline-size: 7.5rem;
  border: var(--project-border-width) solid transparent;
  background: var(--project-highlight);
  color: var(--project-on-highlight);
  box-shadow: 0 1px 2px color-mix(in srgb, var(--project-highlight) 36%, transparent);
}
.subject-project .project-agent-create button.agent-builder-submit:hover:enabled {
  background: color-mix(in srgb, var(--project-highlight) 86%, #000);
  box-shadow: 0 3px 8px color-mix(in srgb, var(--project-highlight) 28%, transparent);
  transform: translateY(-1px);
}
.subject-project .project-agent-create button.agent-builder-submit:active:enabled { transform: translateY(0); }
.subject-project .project-agent-create button.agent-builder-cancel:focus-visible,
.subject-project .project-agent-create button.agent-builder-submit:focus-visible {
  outline: 2px solid var(--project-focus);
  outline-offset: 2px;
}
.subject-project .project-agent-create button:disabled { cursor: not-allowed; opacity: 0.5; box-shadow: none; transform: none; }
@container (max-width: 45rem) {
  .subject-project .project-agent-create .agent-builder-source-grid,
  .subject-project .project-agent-create .agent-builder-info-grid { grid-template-columns: minmax(0, 1fr); }
  .subject-project .project-agent-create .agent-builder-member {
    grid-template-columns: minmax(0, 1fr);
    align-items: stretch;
    gap: 0.5rem;
  }
  .subject-project .project-agent-create .agent-builder-alias { padding-inline-start: 1.625rem; }
}
@container (max-width: 30rem) {
  .subject-project .project-agent-create .agent-builder-card { padding: 1rem; }
  .subject-project .project-agent-create .agent-builder-hero { padding: 1rem; }
  .subject-project .project-agent-create .agent-builder-footer { align-items: stretch; }
  .subject-project .project-agent-create .agent-builder-actions { margin-inline-start: 0; }
  .subject-project .project-agent-create button.agent-builder-cancel,
  .subject-project .project-agent-create button.agent-builder-submit { flex: 1 1 0; }
}
`;
