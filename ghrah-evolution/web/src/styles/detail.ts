/** 原始 EvolutionTaskView.vue 的 scoped style：原依赖 data-v 属性，这里统一收敛到 .evolution-page 下，避免污染宿主。 */
export const detailCss = `.evolution-page {
.evo-detail {
  container-name: evo-detail;
  container-type: inline-size;
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 100%;
  color: var(--text, var(--color-text));
  font-family: var(--sans, inherit);
  font-size: 0.8125rem;
}

.evo-hero {
  padding: 2px 2px 0;
}

.evo-eyebrow {
  color: var(--faint, var(--color-text-subtle));
  font: 10px var(--mono, monospace);
  letter-spacing: 0.12em;
  text-transform: uppercase;
}

.evo-hero-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-top: 6px;
}

.evo-title-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}

.evo-title {
  margin: 0 6px 0 0;
  font-size: 1.25rem;
  line-height: 1.2;
  font-weight: 700;
  letter-spacing: -0.02em;
  word-break: break-all;
}

.evo-meta {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
  margin-top: 7px;
  color: var(--muted, var(--color-text-muted));
  font-size: 0.6875rem;
}

.evo-sep {
  color: var(--faint, var(--color-text-subtle));
}

.evo-hero-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: flex-end;
}

.evo-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 32px;
  padding: 0 12px;
  border: 1px solid var(--border, var(--color-border));
  border-radius: 8px;
  background: var(--panel-2, var(--color-surface-2));
  color: var(--text, var(--color-text));
  font: 12px var(--sans, inherit);
  cursor: pointer;
  white-space: nowrap;
}

.evo-btn:hover:not(:disabled) {
  border-color: var(--accent, var(--color-selected-line));
}

.evo-btn:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.evo-btn.primary {
  border-color: var(--accent, var(--color-selected-line));
  background: var(--accent, var(--color-selected-line));
  color: var(--bg, var(--color-bg));
  font-weight: 600;
}

.evo-btn.danger {
  border-color: var(--red, var(--color-danger));
  color: var(--red, var(--color-danger));
}

.evo-link {
  border: 0;
  background: transparent;
  color: var(--accent, var(--color-selected-line));
  font: 11px var(--sans, inherit);
  cursor: pointer;
}

.evo-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 7px;
  border: 1px solid var(--border-soft, var(--color-border));
  border-radius: 999px;
  background: var(--panel-2, var(--color-surface-2));
  color: var(--muted, var(--color-text-muted));
  font: 10px var(--mono, monospace);
  white-space: nowrap;
}

.evo-chip.done {
  border-color: color-mix(in srgb, var(--green, var(--color-success)) 45%, transparent);
  background: var(--green-soft, transparent);
  color: var(--green, var(--color-success));
}

.evo-chip.active,
.evo-chip.accent {
  border-color: color-mix(in srgb, var(--accent, var(--color-selected-line)) 45%, transparent);
  background: var(--accent-soft, transparent);
  color: var(--accent, var(--color-selected-line));
}

.evo-chip.warn {
  border-color: color-mix(in srgb, var(--amber, var(--color-warn)) 45%, transparent);
  background: var(--amber-soft, transparent);
  color: var(--amber, var(--color-warn));
}

.evo-chip.danger {
  border-color: color-mix(in srgb, var(--red, var(--color-danger)) 45%, transparent);
  background: var(--red-soft, transparent);
  color: var(--red, var(--color-danger));
}

.evo-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.evo-rail {
  position: relative;
  display: flex;
  justify-content: space-between;
  gap: 4px;
  padding: 10px 12px 12px;
  border: 1px solid var(--border-soft, var(--color-border));
  border-radius: 12px;
  background: var(--panel, var(--color-surface));
}

.evo-rail-line {
  position: absolute;
  top: 27px;
  left: 52px;
  right: 52px;
  height: 1px;
  background: var(--border, var(--color-border));
}

.evo-rail-line i {
  display: block;
  height: 1px;
  background: var(--green, var(--color-success));
  transition: width 0.3s ease;
}

.evo-stage {
  position: relative;
  z-index: 1;
  display: flex;
  flex: 1;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  border: 0;
  background: transparent;
  color: var(--text, var(--color-text));
  cursor: pointer;
  padding: 0 4px;
}

.evo-stage-num {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border: 1px solid var(--border, var(--color-border));
  border-radius: 50%;
  background: var(--bg-elevated, var(--color-surface-2));
  color: var(--faint, var(--color-text-subtle));
  font: 12px var(--mono, monospace);
}

.evo-stage.done .evo-stage-num {
  border-color: var(--green, var(--color-success));
  color: var(--green, var(--color-success));
}

.evo-stage.active .evo-stage-num {
  border-color: var(--accent, var(--color-selected-line));
  color: var(--accent, var(--color-selected-line));
  box-shadow: 0 0 0 4px var(--accent-soft, transparent);
}

.evo-stage.danger .evo-stage-num {
  border-color: var(--red, var(--color-danger));
  color: var(--red, var(--color-danger));
}

.evo-stage-name {
  font-size: 0.78125rem;
  font-weight: 600;
}

.evo-stage-metric {
  color: var(--faint, var(--color-text-subtle));
  font: 10px var(--mono, monospace);
  text-align: center;
}

.evo-tabs {
  display: flex;
  gap: 4px;
  padding: 0 4px;
  border-bottom: 1px solid var(--border-soft, var(--color-border));
  overflow-x: auto;
}

.evo-tab {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 10px 13px 9px;
  border: 0;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: var(--muted, var(--color-text-muted));
  font: 12.5px var(--sans, inherit);
  cursor: pointer;
  white-space: nowrap;
}

.evo-tab.active {
  border-bottom-color: var(--accent, var(--color-selected-line));
  color: var(--text, var(--color-text));
}

.evo-tab-count {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--panel-3, var(--color-surface-3));
  color: var(--faint, var(--color-text-subtle));
  font: 10px var(--mono, monospace);
}

.evo-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 330px;
  gap: 14px;
  align-items: start;
}

.evo-main {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.evo-inspector {
  display: flex;
  flex-direction: column;
  gap: 12px;
  position: sticky;
  top: 8px;
}

.evo-kpis {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.evo-kpis.compact {
  gap: 8px;
  margin-bottom: 12px;
}

.evo-kpi {
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--border-soft, var(--color-border));
  border-radius: 10px;
  background: var(--panel, var(--color-surface));
}

.evo-kpi-value {
  color: var(--text, var(--color-text));
  font: 22px/1.15 var(--mono, monospace);
  font-weight: 700;
  overflow-wrap: anywhere;
}

.evo-kpi-label {
  margin-top: 4px;
  color: var(--muted, var(--color-text-muted));
  font-size: 0.6875rem;
}

.evo-kpi-hint {
  margin-top: 2px;
  color: var(--faint, var(--color-text-subtle));
  font: 9.5px var(--mono, monospace);
}

.evo-kpi.good .evo-kpi-value {
  color: var(--green, var(--color-success));
}

.evo-kpi.bad .evo-kpi-value {
  color: var(--red, var(--color-danger));
}

.evo-two-col {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  align-items: start;
}

.evo-card {
  min-width: 0;
  border: 1px solid var(--border-soft, var(--color-border));
  border-radius: 12px;
  background: var(--panel, var(--color-surface));
  overflow: hidden;
}

.evo-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--border-soft, var(--color-border));
}

.evo-card-title {
  color: var(--text, var(--color-text));
  font-size: 0.78125rem;
  font-weight: 650;
}

.evo-card-sub {
  margin-top: 2px;
  color: var(--faint, var(--color-text-subtle));
  font-size: 0.65625rem;
}

.evo-card-body {
  padding: 12px 14px;
}

.evo-stage-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr) auto auto;
  gap: 10px;
  align-items: center;
  width: 100%;
  padding: 8px 0;
  border: 0;
  border-top: 1px solid var(--border-soft, var(--color-border));
  background: transparent;
  color: var(--text, var(--color-text));
  text-align: left;
  cursor: pointer;
}

.evo-stage-row:first-child {
  border-top: 0;
}

.evo-stage-row.compact {
  grid-template-columns: minmax(0, 1fr) auto auto;
}

.evo-stage-row-name {
  font-size: 0.75rem;
}

.evo-stage-row-note {
  color: var(--faint, var(--color-text-subtle));
  font-size: 0.65625rem;
}

.evo-stage-row-size {
  color: var(--faint, var(--color-text-subtle));
  font-size: 0.625rem;
}

.evo-kv {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 6px 0;
  border-bottom: 1px dashed var(--border-soft, var(--color-border));
}

.evo-kv:last-child {
  border-bottom: 0;
}

.evo-kv > span {
  color: var(--muted, var(--color-text-muted));
  font-size: 0.6875rem;
}

.evo-kv > b {
  color: var(--text, var(--color-text));
  font-size: 0.71875rem;
  font-weight: 600;
  text-align: right;
  overflow-wrap: anywhere;
}

.evo-kv.strong > b {
  color: var(--green, var(--color-success));
}

.evo-meta-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  column-gap: 24px;
}

.evo-table-wrap {
  padding: 4px 8px 8px;
  overflow-x: auto;
}

.evo-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.6875rem;
}

.evo-table th {
  padding: 7px 8px;
  border-bottom: 1px solid var(--border, var(--color-border));
  color: var(--faint, var(--color-text-subtle));
  font: 10px var(--mono, monospace);
  text-align: left;
  white-space: nowrap;
}

.evo-table td {
  padding: 8px;
  border-bottom: 1px solid var(--border-soft, var(--color-border));
  color: var(--text, var(--color-text));
  vertical-align: top;
}

.evo-table tr:last-child td {
  border-bottom: 0;
}

.evo-clamp {
  max-width: 420px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.evo-empty {
  padding: 18px 8px;
  color: var(--faint, var(--color-text-subtle));
  font-size: 0.6875rem;
  text-align: center;
}

.evo-toolbar {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
  padding: 2px 0;
}

.evo-toolbar-label {
  color: var(--faint, var(--color-text-subtle));
  font: 10px var(--mono, monospace);
}

.evo-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 9px;
  border: 1px solid var(--border, var(--color-border));
  border-radius: 7px;
  background: var(--panel, var(--color-surface));
  color: var(--muted, var(--color-text-muted));
  font: 10.5px var(--mono, monospace);
  cursor: pointer;
}

.evo-pill.active {
  border-color: var(--accent, var(--color-selected-line));
  background: var(--accent-soft, transparent);
  color: var(--accent, var(--color-selected-line));
}

.evo-pill > span {
  color: var(--faint, var(--color-text-subtle));
}

.evo-record {
  padding: 10px 0;
  border-top: 1px solid var(--border-soft, var(--color-border));
}

.evo-record:first-child {
  border-top: 0;
  padding-top: 0;
}

.evo-record-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.evo-record-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  margin-top: 7px;
}

.evo-record-grid p {
  margin: 3px 0 0;
  color: var(--muted, var(--color-text-muted));
  font-size: 0.6875rem;
  line-height: 1.55;
}

.evo-record-note {
  margin-top: 7px;
  padding: 7px 9px;
  border-left: 2px solid var(--accent, var(--color-selected-line));
  background: var(--bg-elevated, var(--color-surface-2));
  color: var(--muted, var(--color-text-muted));
  font-size: 0.6875rem;
  line-height: 1.55;
}

.evo-cluster {
  padding: 9px 0;
  border-top: 1px solid var(--border-soft, var(--color-border));
}

.evo-cluster:first-child {
  border-top: 0;
  padding-top: 0;
}

.evo-cluster-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.evo-cluster p {
  margin: 4px 0;
  color: var(--muted, var(--color-text-muted));
  font-size: 0.6875rem;
  line-height: 1.55;
}

.evo-patch {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 4px 8px;
  padding: 7px 0;
  border-top: 1px solid var(--border-soft, var(--color-border));
}

.evo-patch:first-child {
  border-top: 0;
}

.evo-patch .evo-faint {
  grid-column: 2;
}

.evo-patch-file {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.evo-files {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px solid var(--border-soft, var(--color-border));
}

.evo-file {
  padding: 2px 6px;
  border: 1px solid var(--border-soft, var(--color-border));
  border-radius: 4px;
  color: var(--muted, var(--color-text-muted));
  font-size: 0.59375rem;
}

.evo-callout {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 11px 13px;
  border: 1px solid var(--border, var(--color-border));
  border-left: 3px solid var(--accent, var(--color-selected-line));
  border-radius: 8px;
  background: var(--bg-elevated, var(--color-surface-2));
  color: var(--muted, var(--color-text-muted));
  font-size: 0.71875rem;
  line-height: 1.55;
}

.evo-callout.warn {
  border-left-color: var(--amber, var(--color-warn));
  color: var(--amber, var(--color-warn));
}

.evo-check {
  display: grid;
  grid-template-columns: 16px minmax(0, 1fr);
  gap: 2px 7px;
  padding: 6px 0;
  border-top: 1px solid var(--border-soft, var(--color-border));
}

.evo-check:first-child {
  border-top: 0;
}

.evo-check .evo-faint {
  grid-column: 2;
  font-size: 0.625rem;
  overflow-wrap: anywhere;
}

.evo-check-icon {
  color: var(--green, var(--color-success));
}

.evo-check-icon.bad {
  color: var(--red, var(--color-danger));
}

.evo-actions-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.evo-actions-col {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.evo-report-outcome {
  margin: 4px 0 18px;
  padding: 14px 16px;
  border: 1px solid var(--border-soft, var(--color-border));
  border-left: 3px solid var(--accent, var(--color-selected-line));
  border-radius: 8px;
  background: var(--panel-2, var(--color-surface-2));
}

.evo-report-outcome-label {
  margin-bottom: 8px;
  color: var(--accent, var(--color-selected-line));
  font: 600 0.72rem/1.4 var(--mono, monospace);
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.evo-report-outcome-list {
  margin: 0;
  padding-left: 1.1em;
  color: var(--text, var(--color-text));
  font-size: 0.95rem;
  line-height: 1.65;
}

.evo-report-outcome-list li + li {
  margin-top: 4px;
}

.evo-report-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
}

.evo-report-label {
  margin-bottom: 8px;
  color: var(--muted, var(--color-text-muted));
  font: 600 0.72rem/1.4 var(--mono, monospace);
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.evo-report-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 0;
  border-top: 1px solid var(--border-soft, var(--color-border));
  font-size: 0.82rem;
  line-height: 1.45;
}

.evo-report-grid .evo-empty {
  margin-top: 8px;
  padding: 14px 16px;
  border: 1px solid var(--border-soft, var(--color-border));
  border-radius: 8px;
  background: var(--panel-2, var(--color-surface-2));
  color: var(--text, var(--color-text));
  font-size: 0.92rem;
  font-weight: 500;
  line-height: 1.6;
  text-align: left;
}

.evo-report-item:first-of-type {
  border-top: 0;
}

.evo-faint {
  color: var(--faint, var(--color-text-subtle));
}

.evo-wrap {
  overflow-wrap: anywhere;
}

.evo-raw {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: flex;
  justify-content: flex-end;
  background: rgba(0, 0, 0, 0.45);
}

.evo-raw-panel {
  display: flex;
  flex-direction: column;
  width: min(760px, 92vw);
  height: 100%;
  border-left: 1px solid var(--border, var(--color-border));
  background: var(--bg-elevated, var(--color-surface-2));
  box-shadow: -20px 0 50px rgba(0, 0, 0, 0.35);
}

.evo-raw-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border-soft, var(--color-border));
}

.evo-select {
  height: 30px;
  padding: 0 8px;
  border: 1px solid var(--border, var(--color-border));
  border-radius: 7px;
  background: var(--panel, var(--color-surface));
  color: var(--text, var(--color-text));
  font: 11px var(--mono, monospace);
}

.evo-raw-code {
  flex: 1;
  min-width: 0;
  margin: 0;
  padding: 14px 16px;
  overflow: auto;
  color: var(--muted, var(--color-text-muted));
  font: 10.5px/1.6 var(--mono, monospace);
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  word-break: break-word;
}

@container evo-detail (max-width: 1120px) {
  .evo-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .evo-inspector {
    position: static;
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@container evo-detail (max-width: 960px) {
  .evo-kpis,
  .evo-report-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .evo-two-col {
    grid-template-columns: minmax(0, 1fr);
  }

  .evo-inspector {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .evo-stage-row {
    grid-template-columns: minmax(0, 1fr) auto auto;
  }

  .evo-stage-row-note {
    display: none;
  }
}

@container evo-detail (max-width: 720px) {
  .evo-hero-row {
    flex-direction: column;
    gap: 8px;
  }

  .evo-hero-actions {
    justify-content: flex-start;
  }

  .evo-stage-metric {
    display: none;
  }

  .evo-stage-name {
    font-size: 0.6875rem;
  }

  .evo-stage {
    padding: 0 2px;
  }

  .evo-rail {
    gap: 2px;
    padding-right: 6px;
    padding-left: 6px;
  }

  .evo-rail-line {
    right: 32px;
    left: 32px;
  }

  .evo-kpis {
    gap: 8px;
  }

  .evo-kpi {
    padding: 10px 12px;
  }

  .evo-kpi-value {
    font-size: 1.25rem;
  }
}

@container evo-detail (max-width: 540px) {
  .evo-kpis,
  .evo-report-grid,
  .evo-inspector {
    grid-template-columns: minmax(0, 1fr);
  }

  .evo-rail {
    justify-content: flex-start;
    overflow-x: auto;
  }

  .evo-rail-line {
    display: none;
  }

  .evo-stage {
    flex: 0 0 64px;
  }

  .evo-tabs {
    padding: 0;
  }

  .evo-tab {
    padding: 10px 9px 9px;
  }

  .evo-title {
    font-size: 1.0625rem;
  }
}

@media (max-width: 1180px) {
  .evo-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .evo-inspector {
    position: static;
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@media (max-width: 900px) {
  .evo-kpis,
  .evo-inspector,
  .evo-report-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .evo-two-col {
    grid-template-columns: minmax(0, 1fr);
  }

  .evo-stage-metric {
    display: none;
  }
}
}
`;
