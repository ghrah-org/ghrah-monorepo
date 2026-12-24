/** 原始 evolution.vue 的 scoped style：embedded 宿主 token 覆盖与容器查询，选择器已以 .evolution-page 为根。 */
export const pageCss = `.evolution-page.is-embedded {
  container-name: evolution-page;
  container-type: inline-size;

  --color-bg: var(--ghrah-ui-color-canvas, light-dark(#fcfaf4, #101312));
  --color-surface: var(--ghrah-ui-color-surface, light-dark(#ffffff, #171a18));
  --color-surface-2: var(--ghrah-ui-color-field, light-dark(#f4f1e8, #1f2320));
  --color-surface-3: var(--ghrah-ui-color-hover, light-dark(#ebe7db, #262b27));
  --color-border: var(--ghrah-ui-color-border, light-dark(#e2ded2, #2b302c));
  --color-border-strong: var(--ghrah-ui-color-border-strong, light-dark(#c9c5b7, #3e443f));
  --color-text: var(--ghrah-ui-color-text, light-dark(#1b1a17, #ecede8));
  --color-text-muted: var(--ghrah-ui-color-text-muted, light-dark(#56544e, #a9ada6));
  --color-text-subtle: var(--ghrah-ui-color-text-subtle, light-dark(#7e7b73, #7e827c));
  --color-selected: var(--ghrah-ui-color-selected, light-dark(#ebe7db, #232824));
  --color-selected-line: var(--ghrah-ui-color-focus, light-dark(#1b1a17, #86b7c2));
  --color-danger: var(--ghrah-ui-color-danger, light-dark(#b23a2e, #e08a80));
  --color-success: var(--ghrah-ui-color-success, light-dark(#2c7a55, #57b98d));
  --color-warn: var(--ghrah-ui-color-warn, light-dark(#8a6a1f, #d6a94f));
  --spacing-2: var(--ghrah-ui-space-2, 0.5rem);
  --spacing-3: var(--ghrah-ui-space-3, 0.75rem);
  --spacing-4: var(--ghrah-ui-space-4, 1rem);
  --font-ui-body: var(--ghrah-ui-font-size-body, 0.875rem);
  --font-ui-eyebrow: var(--ghrah-ui-font-size-caption, 0.75rem);
  --bg: var(--color-bg);
  --bg-elevated: var(--color-surface-2);
  --panel: var(--color-surface);
  --panel-2: var(--color-surface-2);
  --panel-3: var(--color-surface-3);
  --border: var(--color-border);
  --border-soft: var(--color-border);
  --text: var(--color-text);
  --muted: var(--color-text-muted);
  --faint: var(--color-text-subtle);
  --accent: var(--color-selected-line);
  --accent-soft: var(--color-selected);
  --green: var(--color-success);
  --green-soft: var(--color-surface-2);
  --amber: var(--color-warn);
  --amber-soft: var(--color-surface-2);
  --red: var(--color-danger);
  --red-soft: var(--color-surface-2);
  --purple: var(--color-selected-line);
  --purple-soft: var(--color-surface-2);
  --shadow: none;
  height: 100%;
  color-scheme: var(--ghrah-ui-color-scheme, light dark);
  background: var(--color-bg);
  color: var(--color-text);
  font-family: inherit;
  font-size: var(--font-ui-body);
}

.evolution-page.is-embedded .app {
  min-width: 0;
}

.evolution-page.is-embedded .shell {
  background: var(--color-bg);
}

.evolution-page.is-embedded .sidebar {
  border-color: var(--color-border);
  background: var(--color-surface);
}

.evolution-page.is-embedded .workspace {
  padding: var(--spacing-3) var(--spacing-4) var(--spacing-4);
}

.evolution-page.is-embedded .content-grid {
  grid-template-columns: minmax(0, 1fr) 18.75rem;
  gap: var(--spacing-3);
}

.evolution-page.is-embedded .card {
  border-color: var(--color-border);
  background: var(--color-surface);
  box-shadow: none;
}

.evolution-page.is-embedded .panel-head {
  display: flex;
  flex: 0 0 auto;
  gap: var(--spacing-4);
  align-items: center;
  justify-content: flex-end;
  padding: var(--spacing-2) var(--spacing-4);
  border-bottom: 1px solid var(--color-border);
  background: var(--color-bg);
}

.evolution-page.is-embedded .panel-head-main {
  min-width: 0;
}

.evolution-page.is-embedded .panel-eyebrow {
  color: var(--color-text-muted);
  font-size: var(--font-ui-eyebrow);
  font-weight: 600;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}

.evolution-page.is-embedded .panel-title {
  margin: 0.25rem 0 0;
  font-size: 1.0625rem;
  font-weight: 600;
  letter-spacing: 0;
}

.evolution-page.is-embedded .panel-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
  margin: 0.375rem 0 0;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.evolution-page.is-embedded .panel-head .top-actions {
  flex-wrap: wrap;
  justify-content: flex-end;
}

@media (max-width: 1200px) {
  .evolution-page.is-embedded .shell {
    grid-template-columns: 15rem minmax(0, 1fr);
  }

  .evolution-page.is-embedded .content-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@container evolution-page (max-width: 980px) {
  .evolution-page.is-embedded .shell {
    grid-template-columns: 12.5rem minmax(0, 1fr);
  }

  .evolution-page.is-embedded .workspace {
    padding: var(--spacing-3);
  }
}

@container evolution-page (max-width: 720px) {
  .evolution-page.is-embedded .shell {
    grid-template-rows: auto minmax(0, 1fr);
    grid-template-columns: minmax(0, 1fr);
  }

  .evolution-page.is-embedded .sidebar {
    max-height: 13rem;
    border-right: 0;
    border-bottom: 1px solid var(--color-border);
  }

  .evolution-page.is-embedded .task-list {
    max-height: 8rem;
  }
}

.evolution-page.is-embedded .conn {
  border-color: var(--color-border);
  background: var(--color-surface-2);
  color: var(--color-text-muted);
}

.evolution-page.is-embedded .task-item:hover {
  border-color: var(--color-border);
  background: var(--color-surface-2);
}

.evolution-page.is-embedded .task-item.selected {
  border-color: var(--color-border-strong);
  background: var(--color-selected);
}

.evolution-page.is-embedded .task-item .id {
  color: var(--color-text);
}

.evolution-page.is-embedded .task-head {
  display: none;
}

.evolution-page.is-embedded .stage-rail {
  margin-top: 0;
  border-color: var(--color-border);
  background: var(--color-surface-2);
}

.evolution-page.is-embedded .stage-node {
  background: var(--color-surface);
}

.evolution-page.is-embedded .metric {
  border-color: var(--color-border);
  background: var(--color-surface-2);
}

.evolution-page.is-embedded .metric .v {
  color: var(--color-text);
}

.evolution-page.is-embedded .run-card {
  border-color: var(--color-border);
  background: var(--color-surface-2);
}

.evolution-page.is-embedded .run-model {
  color: var(--color-text);
}

.evolution-page.is-embedded .log-text b {
  color: var(--color-text);
}

.evolution-page.is-embedded .artifact:hover {
  color: var(--color-text);
}

.evolution-page.is-embedded .stage-label,
.evolution-page.is-embedded .stage-note {
  color: var(--color-text-subtle);
}

.evolution-page.is-embedded .stage.done .stage-label,
.evolution-page.is-embedded .stage.active .stage-label {
  color: var(--color-text);
}

.evolution-page.is-embedded .stage.danger .stage-label {
  color: var(--color-danger);
}

.evolution-page.is-embedded .kv .v {
  color: var(--color-text);
}

.evolution-page.is-embedded .task-sub {
  color: var(--color-text-muted);
}

.evolution-page.is-embedded .card-sub,
.evolution-page.is-embedded .run-hint,
.evolution-page.is-embedded .metric .k {
  color: var(--color-text-subtle);
}

.evolution-page.is-embedded .empty {
  border-color: var(--color-border);
  background: var(--color-surface-2);
  color: var(--color-text-subtle);
}

/* Task creation modal: readable scale and theme surfaces. */
.evolution-page.is-embedded .modal.wide {
  width: min(70rem, 96vw);
  font-size: 0.875rem;
}

.evolution-page.is-embedded .modal {
  border-color: var(--color-border);
  background: var(--color-surface);
  color: var(--color-text);
}

.evolution-page.is-embedded .modal-head {
  padding: 1.25rem 1.5rem 1rem;
  border-color: var(--color-border);
}

.evolution-page.is-embedded .modal-title {
  font-size: 1.25rem;
  font-weight: 650;
}

.evolution-page.is-embedded .modal-sub {
  margin-top: 0.375rem;
  color: var(--color-text-muted);
  font-size: 0.875rem;
  line-height: 1.55;
}

.evolution-page.is-embedded .modal-body {
  padding: 1.125rem 1.5rem;
  gap: 1rem;
}

.evolution-page.is-embedded .catalog-grid {
  grid-template-columns: minmax(0, 1fr) 21rem;
  gap: 1rem;
}

.evolution-page.is-embedded .catalog-panel {
  border-color: var(--color-border);
  background: var(--color-surface-2);
}

.evolution-page.is-embedded .catalog-head,
.evolution-page.is-embedded .catalog-tools {
  padding: 0.75rem 0.875rem;
  border-color: var(--color-border);
}

.evolution-page.is-embedded .catalog-title {
  color: var(--color-text);
  font-size: 0.8125rem;
}

.evolution-page.is-embedded .catalog-count,
.evolution-page.is-embedded .catalog-group {
  color: var(--color-text-subtle);
  font-size: 0.75rem;
}

.evolution-page.is-embedded .catalog-list {
  max-height: 27rem;
  padding: 0.375rem 0.5rem 0.625rem;
}

.evolution-page.is-embedded .trajectory-row {
  gap: 0.625rem;
  padding: 0.625rem 0.5rem;
}

.evolution-page.is-embedded .trajectory-row:hover,
.evolution-page.is-embedded .ability-option:hover {
  background: var(--color-surface-3);
}

.evolution-page.is-embedded .trajectory-row.checked,
.evolution-page.is-embedded .ability-option.checked {
  border-color: var(--color-border-strong);
  background: var(--color-selected);
}

.evolution-page.is-embedded .trajectory-title {
  color: var(--color-text);
  font-size: 0.875rem;
  line-height: 1.45;
}

.evolution-page.is-embedded .trajectory-meta,
.evolution-page.is-embedded .trajectory-time {
  color: var(--color-text-subtle);
  font-size: 0.75rem;
}

.evolution-page.is-embedded .ability-list {
  padding: 0.5rem;
  gap: 0.375rem;
}

.evolution-page.is-embedded .ability-option {
  gap: 0.625rem;
  padding: 0.6875rem 0.625rem;
}

.evolution-page.is-embedded .ability-name {
  color: var(--color-text);
  font-size: 0.875rem;
}

.evolution-page.is-embedded .ability-title {
  color: var(--color-text-muted);
  font-size: 0.8125rem;
  margin-top: 0.25rem;
}

.evolution-page.is-embedded .ability-meta {
  color: var(--color-text-subtle);
  font-size: 0.75rem;
  margin-top: 0.25rem;
}

.evolution-page.is-embedded .field label {
  color: var(--color-text-muted);
  font-size: 0.8125rem;
  margin-bottom: 0.375rem;
}

.evolution-page.is-embedded .field input,
.evolution-page.is-embedded .field select {
  height: 2.25rem;
  border-color: var(--color-border);
  background: var(--color-surface);
  color: var(--color-text);
  font-size: 0.8125rem;
}

.evolution-page.is-embedded .selection-bar {
  padding: 0.75rem 0.875rem;
  border-color: var(--color-border);
  background: var(--color-surface-2);
  color: var(--color-text-muted);
  font-size: 0.8125rem;
}

.evolution-page.is-embedded .selection-bar b {
  color: var(--color-text);
  font-size: 0.8125rem;
}

.evolution-page.is-embedded .modal-foot {
  padding: 1rem 1.5rem;
  border-color: var(--color-border);
}

.evolution-page.is-embedded .btn {
  border-color: var(--color-border);
  background: var(--color-surface);
  color: var(--color-text);
}

.evolution-page.is-embedded .btn:hover:not(:disabled) {
  border-color: var(--color-border-strong);
  background: var(--color-surface-2);
}

.evolution-page.is-embedded .btn.icon {
  color: var(--color-text-muted);
}

.evolution-page.is-embedded .modal-foot .btn {
  height: 2.25rem;
  font-size: 0.8125rem;
}

/* Artifacts are read-only: rows are quiet buttons, never download links. */
.artifact-open {
  display: flex;
  width: 100%;
  min-width: 0;
  flex: 1 1 auto;
  align-items: center;
  gap: 0.5rem;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--color-text-muted);
  cursor: pointer;
  font: 0.75rem var(--mono);
  text-align: left;
}

.artifact .file.artifact-open {
  width: auto;
  flex: 1 1 auto;
}

.artifact-open:hover {
  color: var(--color-text);
}

.artifact-icon {
  color: var(--color-text-subtle);
}

.artifact-path {
  min-width: 0;
  flex: 1 1 auto;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.artifact-preview {
  width: min(60rem, 94vw);
}

.artifact-preview-body {
  display: block;
}

.artifact-preview-code {
  max-height: 62vh;
  margin: 0;
  padding: 1rem;
  overflow: auto;
  border: 1px solid var(--color-border);
  border-radius: 0.5rem;
  background: var(--color-surface-2);
  color: var(--color-text);
  font: 0.75rem/1.6 var(--mono);
  white-space: pre-wrap;
  word-break: break-word;
}

.report-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.75rem;
}

.report-section {
  min-width: 0;
  padding: 0.75rem;
  border: 1px solid var(--color-border);
  border-radius: 0.5rem;
  background: var(--color-surface-2);
}

.report-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  color: var(--color-text-muted);
  font-size: 0.75rem;
  font-weight: 600;
}

.report-label span {
  color: var(--color-text-subtle);
  font-family: var(--mono);
}

.report-list {
  display: grid;
  gap: 0.4rem;
  margin: 0.5rem 0 0;
  padding-left: 1rem;
  color: var(--color-text-muted);
  font-size: 0.8rem;
}

.report-list li {
  min-width: 0;
  overflow-wrap: anywhere;
}

.report-list b {
  margin-right: 0.4rem;
  color: var(--color-text);
  font-weight: 500;
}

.report-notices {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  margin-top: 0.75rem;
}

@media (max-width: 900px) {
  .report-grid {
    grid-template-columns: 1fr;
  }
}`;
