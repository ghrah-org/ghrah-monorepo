export const workspaceStyles = `
/* Workspace 管理页：页头、关联卡片、目录卡片与空状态。 */
.subject-project .project-panel.workspace-panel {
  gap: 1.25rem;
  inline-size: min(100%, 62rem);
  margin-inline: auto;
  padding: 0.5rem 0 2rem;
  border: 0;
  background: transparent;
}
.subject-project .workspace-panel .ws-page-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 1rem;
}
.subject-project .workspace-panel .ws-page-title {
  display: flex;
  align-items: center;
  gap: 0.625rem;
  margin: 0;
  font-size: 1.25rem;
  font-weight: 650;
  letter-spacing: -0.01em;
}
.subject-project .workspace-panel .ws-page-mark {
  display: grid;
  flex: none;
  inline-size: 1.75rem;
  block-size: 1.75rem;
  place-items: center;
  border-radius: 0.5rem;
  background: color-mix(in srgb, var(--project-highlight) 12%, var(--project-surface));
  color: var(--project-highlight);
}
.subject-project .workspace-panel .ws-page-sub {
  margin-block-start: 0.375rem;
  color: var(--project-muted);
  font-size: 0.8125rem;
}
.subject-project .workspace-panel .ws-page-count {
  flex: none;
  align-self: center;
  padding: 0.1875rem 0.625rem;
  border: var(--project-border-width) solid var(--project-border);
  border-radius: 999px;
  background: var(--project-surface);
  color: var(--project-muted);
  font-size: 0.75rem;
  white-space: nowrap;
}
.subject-project .workspace-panel .ws-page-count b {
  color: var(--project-text);
  font-variant-numeric: tabular-nums;
  font-weight: 700;
}
.subject-project .workspace-panel .ws-attach {
  display: grid;
  gap: 0.875rem;
  padding: 0.875rem 1rem 1rem;
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-lg);
  background: var(--project-surface);
}
.subject-project .workspace-panel .ws-card-head {
  display: flex;
  align-items: flex-start;
  gap: 0.625rem;
}
.subject-project .workspace-panel .ws-card-icon {
  display: grid;
  flex: none;
  inline-size: 1.75rem;
  block-size: 1.75rem;
  place-items: center;
  border-radius: 0.375rem;
  background: color-mix(in srgb, var(--project-highlight) 12%, var(--project-surface));
  color: var(--project-highlight);
}
.subject-project .workspace-panel .ws-card-head h3 {
  font-size: 0.875rem;
  font-weight: 650;
}
.subject-project .workspace-panel .ws-card-head p {
  margin-block-start: 0.1875rem;
  color: var(--project-muted);
  font-size: 0.75rem;
}
.subject-project .workspace-panel .ws-attach-grid {
  display: grid;
  grid-template-columns: minmax(0, 0.9fr) minmax(0, 1.6fr) auto;
  align-items: end;
  gap: 0.75rem;
}
.subject-project .workspace-panel .ws-field {
  display: grid;
  gap: 0.375rem;
  min-inline-size: 0;
  color: var(--project-muted);
  font-size: 0.75rem;
}
.subject-project .workspace-panel :where(input:not([type="checkbox"]), select) {
  box-sizing: border-box;
  inline-size: 100%;
  min-inline-size: 0;
  min-block-size: 2.25rem;
  padding: 0 0.625rem;
  border: var(--project-border-width) solid var(--project-border-strong);
  border-radius: var(--project-radius-md);
  background: var(--project-field);
  color: var(--project-text);
  font: inherit;
  font-size: 0.8125rem;
}
.subject-project .workspace-panel input::placeholder {
  color: var(--project-muted);
  opacity: 0.7;
}
.subject-project .workspace-panel .ws-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.375rem;
  min-block-size: 2.25rem;
  padding: 0 0.75rem;
  border: var(--project-border-width) solid var(--project-border-strong);
  border-radius: var(--project-radius-md);
  background: var(--project-surface);
  color: var(--project-text);
  font: inherit;
  font-size: 0.8125rem;
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
}
.subject-project .workspace-panel .ws-btn:hover:not(:disabled) {
  background: var(--project-hover);
}
.subject-project .workspace-panel .ws-btn-sm {
  min-block-size: 2rem;
  padding: 0 0.625rem;
  border-radius: 0.4375rem;
  font-size: 0.75rem;
}
.subject-project .workspace-panel .ws-btn-primary,
.subject-project .workspace-panel .ws-btn-primary:hover:not(:disabled) {
  border-color: var(--project-highlight);
  background: var(--project-highlight);
  color: var(--project-on-highlight);
}
.subject-project .workspace-panel .ws-btn-primary:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--project-highlight) 82%, var(--project-text));
  background: color-mix(in srgb, var(--project-highlight) 82%, var(--project-text));
}
.subject-project .workspace-panel .ws-btn-ghost {
  border-color: transparent;
  background: transparent;
  color: var(--project-muted);
}
.subject-project .workspace-panel .ws-btn-ghost:hover:not(:disabled) {
  background: var(--project-hover);
  color: var(--project-text);
}
.subject-project .workspace-panel .ws-btn-danger {
  border-color: color-mix(in srgb, var(--project-danger) 45%, var(--project-border));
  background: transparent;
  color: var(--project-danger);
}
.subject-project .workspace-panel .ws-btn-danger:hover:not(:disabled) {
  background: color-mix(in srgb, var(--project-danger) 12%, transparent);
}
.subject-project .workspace-panel .ws-hint {
  display: flex;
  align-items: flex-start;
  gap: 0.375rem;
  color: var(--project-muted);
  font-size: 0.75rem;
  line-height: 1.5;
}
.subject-project .workspace-panel .ws-hint svg {
  flex: none;
  margin-block-start: 0.125rem;
}
.subject-project .workspace-panel .ws-list-section {
  display: grid;
  gap: 0.625rem;
}
.subject-project .workspace-panel .ws-list-head {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}
.subject-project .workspace-panel .ws-list-head h3 {
  font-size: 0.8125rem;
  font-weight: 650;
}
.subject-project .workspace-panel .ws-count-chip {
  padding: 0.0625rem 0.4375rem;
  border-radius: 999px;
  background: var(--project-hover);
  color: var(--project-muted);
  font-size: 0.6875rem;
  font-variant-numeric: tabular-nums;
}
.subject-project .workspace-panel .ws-list {
  display: grid;
  gap: 0.625rem;
  margin: 0;
  padding: 0;
  list-style: none;
}
.subject-project .workspace-panel .ws-card {
  display: grid;
  grid-template-columns: 2rem minmax(0, 1fr);
  align-items: start;
  gap: 0.25rem 0.75rem;
  padding: 0.875rem 1rem;
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-lg);
  background: var(--project-surface);
}
.subject-project .workspace-panel .ws-lead {
  display: grid;
  inline-size: 2rem;
  block-size: 2rem;
  place-items: center;
  border-radius: 0.5rem;
  background: color-mix(in srgb, var(--project-highlight) 12%, var(--project-surface));
  color: var(--project-highlight);
}
.subject-project .workspace-panel .ws-card[data-unavailable] .ws-lead {
  background: color-mix(in srgb, var(--project-danger) 12%, var(--project-surface));
  color: var(--project-danger);
}
.subject-project .workspace-panel .ws-main {
  display: grid;
  gap: 0.375rem;
  min-inline-size: 0;
  padding-block-start: 0.0625rem;
}
.subject-project .workspace-panel .ws-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  min-inline-size: 0;
}
.subject-project .workspace-panel .ws-name {
  font-size: 0.875rem;
  font-weight: 650;
  overflow-wrap: anywhere;
}
.subject-project .workspace-panel .ws-badge {
  padding: 0.0625rem 0.4375rem;
  border-radius: 999px;
  font-size: 0.6875rem;
  font-weight: 500;
  white-space: nowrap;
}
.subject-project .workspace-panel .ws-badge-default {
  background: color-mix(in srgb, var(--project-highlight) 14%, transparent);
  color: var(--project-highlight);
}
.subject-project .workspace-panel .ws-badge-danger {
  background: color-mix(in srgb, var(--project-danger) 12%, transparent);
  color: var(--project-danger);
}
.subject-project .workspace-panel .ws-path {
  display: inline-flex;
  align-items: center;
  justify-self: start;
  max-inline-size: 100%;
  padding: 0.1875rem 0.5rem;
  border-radius: 0.375rem;
  background: var(--project-field);
  color: var(--project-muted);
  font-family: ui-monospace, "SFMono-Regular", Consolas, monospace;
  font-size: 0.75rem;
  overflow-wrap: anywhere;
}
.subject-project .workspace-panel .ws-path svg {
  flex: none;
}
.subject-project .workspace-panel .ws-actions {
  grid-column: 1 / -1;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  margin-block-start: 0.75rem;
  padding-block-start: 0.75rem;
  border-block-start: var(--project-border-width) solid var(--project-border);
}
.subject-project .workspace-panel .ws-rename {
  display: flex;
  flex-wrap: wrap;
  flex: 1 1 100%;
  align-items: center;
  gap: 0.5rem;
  min-inline-size: 0;
}
.subject-project .workspace-panel .ws-rename input[name="name"] {
  flex: 1 1 6rem;
  inline-size: auto;
  min-inline-size: 0;
}
.subject-project .workspace-panel .ws-permissions,
.subject-project .workspace-panel .ws-rename .ws-hint {
  flex-basis: 100%;
  margin: 0;
}
.subject-project .workspace-panel .ws-permissions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem 1rem;
}
.subject-project .workspace-panel .ws-option {
  display: flex;
  align-items: center;
  gap: 0.375rem;
  font-size: 0.8125rem;
}
.subject-project .workspace-panel .ws-attach .ws-option {
  margin-block-start: 0.75rem;
}
.subject-project .workspace-panel .ws-option input {
  inline-size: 1rem;
  block-size: 1rem;
  margin: 0;
}
.subject-project .workspace-panel .ws-actions-spacer {
  flex: 1 1 auto;
}
.subject-project .workspace-panel .ws-detach {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}
.subject-project .workspace-panel .ws-detach select {
  inline-size: auto;
  max-inline-size: 12rem;
}
.subject-project .workspace-panel .ws-empty {
  display: grid;
  justify-items: center;
  gap: 0.5rem;
  padding: 2.5rem 1.25rem;
  border: var(--project-border-width) dashed var(--project-border-strong);
  border-radius: var(--project-radius-lg);
  text-align: center;
}
.subject-project .workspace-panel .ws-empty-icon {
  display: grid;
  inline-size: 2rem;
  block-size: 2rem;
  place-items: center;
  border-radius: 0.5rem;
  background: color-mix(in srgb, var(--project-highlight) 12%, var(--project-surface));
  color: var(--project-highlight);
}
.subject-project .workspace-panel .ws-empty h3 {
  font-size: 0.875rem;
  font-weight: 650;
}
.subject-project .workspace-panel .ws-empty p {
  max-inline-size: 30rem;
  color: var(--project-muted);
  font-size: 0.8125rem;
}
.subject-project .workspace-panel .ws-empty .ws-btn {
  margin-block-start: 0.375rem;
}
.subject-project .workspace-panel .ws-more {
  display: flex;
  justify-content: center;
}
.subject-project .workspace-panel .ws-visually-hidden {
  position: absolute;
  inline-size: 1px;
  block-size: 1px;
  margin: -1px;
  padding: 0;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
  border: 0;
}
.subject-project .project-management-views:has(> .workspace-panel) {
  container-type: inline-size;
  container-name: workspace-view;
}
@container workspace-view (width < 40rem) {
  .subject-project .workspace-panel .ws-page-head { flex-direction: column; }
  .subject-project .workspace-panel .ws-page-count { align-self: flex-start; }
  .subject-project .workspace-panel .ws-attach-grid { grid-template-columns: minmax(0, 1fr); }
  .subject-project .workspace-panel .ws-attach-grid .ws-btn-primary { justify-self: start; }
  .subject-project .workspace-panel .ws-actions-spacer { display: none; }
  .subject-project .workspace-panel .ws-rename,
  .subject-project .workspace-panel .ws-detach { flex-basis: 100%; }
}
`;