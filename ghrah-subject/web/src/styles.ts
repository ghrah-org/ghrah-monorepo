import { agentCreationStyles } from "./agent-creation-styles.ts";
import { agentAbilityStyles } from "./agent-ability-styles.ts";

export const styles = `
.subject-project {
  --project-font-size-body: var(--ghrah-ui-font-size-body, 0.875rem);
  --project-font-size-secondary: var(--ghrah-ui-font-size-secondary, 0.8125rem);
  --project-font-size-caption: var(--ghrah-ui-font-size-caption, 0.75rem);
  --project-space-1: var(--ghrah-ui-space-1, 0.25rem);
  --project-space-2: var(--ghrah-ui-space-2, 0.5rem);
  --project-space-3: var(--ghrah-ui-space-3, 0.75rem);
  --project-space-4: var(--ghrah-ui-space-4, 1rem);
  --project-control-padding-block: var(--ghrah-ui-space-control-block, 0.375rem);
  --project-control-padding-inline: var(--ghrah-ui-space-control-inline, 0.625rem);
  --project-radius-sm: var(--ghrah-ui-radius-sm, 0.25rem);
  --project-radius-md: var(--ghrah-ui-radius-md, 0.5rem);
  --project-radius-lg: var(--ghrah-ui-radius-lg, 0.75rem);
  --project-border-width: var(--ghrah-ui-border-width, 1px);
  --project-rail-width: 4rem;
  --project-nav-width: 13.5rem;
  --project-avatar-size: 2.875rem;
  --project-chrome: var(--ghrah-ui-color-chrome, light-dark(#f0ede4, #0a0d0c));
  --project-canvas: var(--ghrah-ui-color-canvas, light-dark(#fcfaf4, #101312));
  --project-surface: var(--ghrah-ui-color-surface, light-dark(#fff, #171a18));
  --project-field: var(--ghrah-ui-color-field, light-dark(#f4f1e8, #1f2320));
  --project-hover: var(--ghrah-ui-color-hover, light-dark(#ebe7db, #262b27));
  --project-selected: var(--ghrah-ui-color-selected, var(--project-surface));
  --project-profile-menu: var(--ghrah-ui-color-popover, light-dark(#fff, #1d201d));
  --project-highlight: var(--ghrah-ui-color-highlight, #5b6ee1);
  --project-on-highlight: var(--ghrah-ui-color-on-highlight, #fff);
  --project-focus: var(--ghrah-ui-color-focus, #6875d8);
  --project-border: var(--ghrah-ui-color-border, light-dark(#e2ded2, #2b302c));
  --project-border-strong: var(--ghrah-ui-color-border-strong, light-dark(#c9c5b7, #3e443f));
  --project-text: var(--ghrah-ui-color-text, light-dark(#1b1a17, #ecede8));
  --project-muted: var(--ghrah-ui-color-text-muted, light-dark(#56544e, #a9ada6));
  --project-accent: var(--ghrah-ui-color-accent, light-dark(#1b1a17, #e9eae4));
  --project-on-accent: var(--ghrah-ui-color-on-accent, light-dark(#fbfbf7, #141614));
  --project-danger: var(--ghrah-ui-color-danger, light-dark(#b23a2e, #e08a80));
  --project-dialog-border: var(--ghrah-ui-color-dialog-border, light-dark(#d8dde6, #3e443f));
  --project-dialog-overlay: var(--ghrah-ui-color-dialog-overlay, light-dark(rgb(15 23 42 / 32%), rgb(0 0 0 / 55%)));

  display: grid;
  grid-template-columns: var(--project-rail-width) var(--project-nav-width) minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr) auto;
  block-size: 100%;
  min-inline-size: 0;
  background: var(--project-chrome);
  color: var(--project-text);
  color-scheme: var(--ghrah-ui-color-scheme, light dark);
  font: var(--project-font-size-body) / var(--ghrah-ui-line-height-body, 1.4)
    var(--ghrah-ui-font-family, system-ui, "PingFang SC", "Microsoft YaHei", sans-serif);
}
.subject-project :where(.project-rail, .project-navigation) {
  min-block-size: 0;
  min-inline-size: 0;
  overflow: hidden auto;
  border-inline-end: var(--project-border-width) solid var(--project-border);
}
.subject-project .project-rail {
  grid-area: 1 / 1;
  display: flex;
  align-items: center;
  flex-direction: column;
  gap: 0.5625rem;
  padding: var(--project-space-3) 0;
}
.subject-project :where(.project-list, .project-navigation ul, .project-records) {
  list-style: none;
  margin: 0;
  padding: 0;
}
.subject-project .project-list { inline-size: 100%; }
.subject-project :where(.project-item, .project-add, .project-rail-more, .project-navigation-row, .project-close) {
  appearance: none;
  border: 0;
  background: transparent;
  color: inherit;
  cursor: pointer;
  font: inherit;
}
.subject-project .project-item {
  position: relative;
  display: grid;
  inline-size: 100%;
  block-size: 3.375rem;
  margin-block-end: 0.1875rem;
  padding: 0;
  place-items: center;
}
.subject-project .project-item::before {
  position: absolute;
  inset-block: 0.3125rem;
  inset-inline-start: 0;
  inline-size: 0.125rem;
  border-radius: 0 999px 999px 0;
  background: var(--project-accent);
  visibility: hidden;
  content: "";
}
.subject-project .project-item[aria-pressed=true]::before { visibility: visible; }
.subject-project .project-avatar {
  display: grid;
  box-sizing: border-box;
  inline-size: var(--project-avatar-size);
  block-size: var(--project-avatar-size);
  place-items: center;
  border: 1px solid #d9dee8;
  border-radius: 50%;
  color: #626a7b;
  background: #fff;
  font-size: 0.75rem;
  font-weight: 800;
  letter-spacing: -0.02em;
}
.subject-project .project-list li:nth-child(4n + 1) .project-avatar { background: #eef0ff; color: #5967cf; }
.subject-project .project-list li:nth-child(4n + 2) .project-avatar { background: #e8f6f1; color: #178165; }
.subject-project .project-list li:nth-child(4n + 3) .project-avatar { background: #fff1e5; color: #b5682a; }
.subject-project .project-list li:nth-child(4n) .project-avatar { background: #f4eefa; color: #8058a5; }
.subject-project .project-item:hover .project-avatar { border-color: #aeb6ca; }
.subject-project .project-list .project-item[aria-pressed=true] .project-avatar {
  border-color: var(--project-highlight);
  background: var(--project-highlight);
  color: var(--project-on-highlight);
}
.subject-project .project-add {
  flex: none;
  display: grid;
  inline-size: 2.625rem;
  block-size: 2.625rem;
  padding: 0;
  place-items: center;
  border: var(--project-border-width) dashed var(--project-border-strong);
  border-radius: 50%;
  background: var(--project-surface);
  font-size: 1.375rem;
  line-height: 1;
}
.subject-project .project-add:hover { border-color: var(--project-text); background: var(--project-hover); }
.subject-project .project-rail-more { padding: var(--project-space-1) 0.625rem; }
.subject-project .project-navigation { grid-area: 1 / 2; padding: var(--project-space-3) 0.625rem; }
.subject-project .project-profile { grid-area: 2 / 1 / 3 / 3; min-inline-size: 0; }
.subject-project .subject-navigation-contents {
  display: flex;
  min-block-size: 100%;
  flex-direction: column;
  gap: var(--project-space-3);
}
.subject-project .project-navigation-name {
  margin: 0 var(--project-space-2) 0.625rem;
  overflow: hidden;
  color: var(--project-muted);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.subject-project .project-navigation ul { display: grid; gap: var(--ghrah-ui-space-text-2, 0.25em); }
.subject-project .project-navigation-row {
  display: flex;
  align-items: center;
  gap: var(--ghrah-ui-space-text-4, 0.5em);
  inline-size: 100%;
  min-block-size: 2rem;
  padding: var(--ghrah-ui-space-text-3, 0.375em) var(--ghrah-ui-space-text-5, 0.625em);
  border-radius: 0.625rem;
  text-align: start;
}
.subject-project .project-navigation-row:hover { background: var(--project-hover); }
.subject-project .project-navigation-row[aria-pressed=true] {
  background: var(--project-selected);
  box-shadow: inset 0.125rem 0 var(--project-accent);
  font-weight: 700;
}
.subject-project .project-navigation-mark { color: #6875d8; font-weight: 800; }
.subject-project .project-workspace {
  position: relative;
  isolation: isolate;
  grid-area: 1 / 3 / 3;
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
  min-block-size: 0;
  min-inline-size: 0;
  margin: var(--project-space-2);
  overflow: hidden;
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-lg);
  background: var(--project-canvas);
}
.subject-project .project-settings-layer { display: contents; }
.subject-project .project-workspace-background {
  position: absolute;
  grid-area: 2 / 1;
  inset: 0;
  inline-size: 100%;
  block-size: 100%;
  object-fit: cover;
  pointer-events: none;
  z-index: -1;
}
.subject-project .project-workspace[data-visible-background] :where(.project-room-header, .turn-card) {
  background-color: var(--project-surface);
}
.subject-project .project-workspace[data-visible-background] :where(.project-empty, .project-room-empty) {
  inline-size: fit-content;
  padding: var(--ghrah-ui-space-text-3, 0.375em) var(--ghrah-ui-space-text-6, 0.75em);
  border-radius: var(--project-radius-sm);
  background-color: var(--project-surface);
}
.subject-project .project-workspace-bar {
  display: flex;
  align-items: center;
  min-block-size: 2.6875rem;
  padding-inline: 0.875rem;
  border-block-end: var(--project-border-width) solid var(--project-border);
  background: var(--project-surface);
}
.subject-project .project-workspace-bar h1 { margin: 0; font-size: var(--project-font-size-body); font-weight: 700; }
.subject-project .project-workspace-content { min-inline-size: 0; overflow: auto; }
.subject-project .project-workspace-content--chat { overflow: hidden; }
.subject-project .project-chat-host { block-size: 100%; min-block-size: 0; container: project-chat / size; }
.subject-project .project-management-views { padding: clamp(0.75rem, 2vw, 1.25rem); }
.subject-project :where(.project-management-views, .project-create-dialog) :where(h2, h3, h4, p) {
  margin: 0;
  overflow-wrap: anywhere;
}
.subject-project .project-empty { color: var(--project-muted); }
.subject-project .project-panel { display: grid; gap: var(--project-space-3); min-inline-size: 0; }
.subject-project .project-panel-header, .subject-project .project-create-header {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 0.625rem;
}
.subject-project .project-panel-header h2 { font-size: var(--ghrah-ui-font-size-page-title, 1.25rem); }
.subject-project .project-status-chip {
  padding: var(--ghrah-ui-space-text-1, 0.125em) var(--ghrah-ui-space-text-4, 0.5em);
  border-radius: 999px;
  background: var(--project-hover);
  color: var(--project-muted);
  white-space: nowrap;
}
.subject-project :where(.project-settings-section, .project-panel:not(.project-settings-panel)) {
  padding: var(--project-space-4);
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-lg);
  background: var(--project-surface);
}
.subject-project .project-settings-details { display: grid; gap: var(--project-space-3); }
.subject-project .project-settings-section { display: grid; gap: var(--project-space-4); justify-items: start; }
.subject-project .project-danger-zone {
  display: grid;
  gap: var(--project-space-3);
  padding: var(--project-space-4);
  border: var(--project-border-width) solid color-mix(in srgb, var(--project-danger) 45%, var(--project-border));
  border-radius: var(--project-radius-lg);
  background: color-mix(in srgb, var(--project-danger) 8%, var(--project-surface));
}
.subject-project .project-danger-zone h3 {
  color: var(--project-danger);
  font-size: var(--ghrah-ui-font-size-section-title, 1rem);
}
.subject-project .project-danger-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--project-space-2) var(--project-space-3);
}
.subject-project .project-danger-row + .project-danger-row {
  padding-block-start: var(--project-space-3);
  border-block-start: var(--project-border-width) solid var(--project-border);
}
.subject-project .project-danger-row p { color: var(--project-muted); }
.subject-project .project-danger-row .project-danger-action {
  color: var(--project-danger);
  border-color: currentColor;
  background: transparent;
}
.subject-project :where(.project-management-views, .project-create-dialog) form {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 0.625rem;
}
.subject-project .project-settings-form, .subject-project .project-create-form {
  display: grid;
  inline-size: min(100%, 32rem);
  align-items: stretch;
}
.subject-project :where(.project-settings-form, .project-create-form) button[type=submit] { justify-self: end; }
.subject-project :where(.project-management-views, .project-create-dialog) label {
  display: grid;
  gap: var(--ghrah-ui-space-text-3, 0.375em);
  min-inline-size: 0;
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
}
.subject-project :where(.project-management-views, .project-create-dialog) :where(button, input, textarea, select) {
  box-sizing: border-box;
  max-inline-size: 100%;
  padding: var(--ghrah-ui-space-text-3, var(--project-control-padding-block))
    var(--ghrah-ui-space-text-6, var(--project-control-padding-inline));
  border: var(--project-border-width) solid var(--project-border-strong);
  border-radius: 0.4375rem;
  background: var(--project-field);
  color: var(--project-text);
  font: inherit;
}
.subject-project :where(.project-management-views, .project-create-dialog) button[type=submit] {
  background: var(--project-accent);
  color: var(--project-on-accent);
  border-color: var(--project-accent);
}
.subject-project :where(.project-management-views, .project-create-dialog) button { cursor: pointer; }
.subject-project :where(.project-rail, .project-management-views, .project-create-dialog) button:disabled {
  opacity: 0.55;
  cursor: default;
}
.subject-project :where(.project-rail, .project-navigation, .project-management-views, .project-create-dialog) :focus-visible {
  outline: 0.125rem solid var(--project-focus);
  outline-offset: -0.125rem;
}
.subject-project .project-records { display: grid; gap: var(--project-space-2); }
.subject-project .project-records > li {
  display: grid;
  justify-items: start;
  gap: var(--project-space-2);
  padding-block: 0.625rem;
  border-block-start: var(--project-border-width) solid var(--project-border);
}
.subject-project .project-agent-panel { container-type: inline-size; }
.subject-project :where(.project-agent-panel-head, .project-agent-detail-head) {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--project-space-3);
}
.subject-project .project-agent-detail-head { justify-content: end; }
.subject-project .project-agent-session-controls {
  display: flex; flex-wrap: wrap; align-items: end; gap: var(--project-space-2);
}
.subject-project .project-agent-session-controls label { min-inline-size: 0; }
.subject-project .project-agent-session-controls select { max-inline-size: 100%; }
.subject-project .project-agent-session-controls h5 { margin: 0; align-self: center; }
.subject-project .project-agent-session-history ol { list-style: none; margin: 0; padding: 0; }
.subject-project .project-agent-session-turn { border-block-start: var(--project-border-width) solid var(--project-border); padding: var(--project-space-3) 0; }
.subject-project .project-agent-session-meta {
  display: flex; flex-wrap: wrap; gap: var(--ghrah-ui-space-text-4, 0.5em); color: var(--project-muted); overflow-wrap: anywhere;
}
.subject-project .project-agent-session-text { white-space: pre-wrap; overflow-wrap: anywhere; }
.subject-project .agent-ability-members { list-style: none; margin: 0; padding: 0; }
.subject-project .agent-chain-detail dl { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: var(--project-space-1) 0.75rem; }
.subject-project .agent-chain-detail dd { margin: 0; overflow-wrap: anywhere; }
.subject-project .agent-ability-missing {
  display: grid;
  gap: var(--project-space-2);
  padding: var(--project-space-3);
  border: var(--project-border-width) solid var(--project-warning, #b66a00);
  border-radius: var(--project-radius-md);
  background: var(--project-warning-soft, #fff7e6);
  color: var(--project-text, inherit);
}
.subject-project .agent-ability-missing ul { display: grid; gap: 0.25rem; margin: 0; padding: 0; list-style: none; }
.subject-project .agent-ability-missing li { display: flex; flex-wrap: wrap; gap: 0.5rem; overflow-wrap: anywhere; }
.subject-project .agent-ability-missing span { color: var(--project-muted); }
.subject-project .agent-ability-package {
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-md);
}
.subject-project .agent-ability-package-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--project-space-2) var(--project-space-3);
  padding: var(--project-space-2) var(--project-space-3);
  border-start-start-radius: inherit;
  border-start-end-radius: inherit;
  background: var(--project-field);
}
.subject-project .agent-ability-package-head > h5 { font-weight: 650; overflow-wrap: anywhere; }
.subject-project .agent-ability-package-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--project-space-2);
}
.subject-project .agent-ability-package-actions label {
  display: inline-flex;
  align-items: center;
  gap: 0.375rem;
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
}
.subject-project .agent-ability-package-actions select { max-inline-size: 10rem; background: var(--project-surface); }
.subject-project .project-agent-block h5 { margin: 0; }
.subject-project .agent-ability-members > li {
  display: grid;
  justify-items: start;
  gap: var(--project-space-2);
  border-block-start: var(--project-border-width) solid var(--project-border);
  padding: var(--project-space-3);
}
.subject-project .agent-ability-member-overview {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-self: stretch;
  gap: var(--project-space-2) var(--project-space-3);
}
.subject-project .agent-ability-member-main {
  display: grid;
  flex: 1 1 16rem;
  min-inline-size: 0;
  gap: var(--project-space-1);
}
.subject-project .agent-ability-member-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--ghrah-ui-space-text-4, 0.5em);
}
.subject-project .agent-ability-member-head h6 { margin: 0; font-size: var(--project-font-size-body); }
.subject-project .agent-ability-version { display: inline-flex; align-items: center; gap: 0.4rem; }
.subject-project .agent-ability-catalog-status { margin: 0; color: var(--project-muted); }
.subject-project .agent-ability-add {
  display: grid;
  gap: var(--project-space-4);
  padding: var(--project-space-4);
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-md);
  background: color-mix(in srgb, var(--project-field) 48%, var(--project-surface));
  box-shadow: inset 0.1875rem 0 0 color-mix(in srgb, var(--project-highlight) 68%, transparent);
}
.subject-project .agent-ability-add-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--project-space-2) var(--project-space-3);
}
.subject-project .agent-ability-add-heading { display: flex; align-items: center; gap: var(--project-space-3); min-inline-size: 0; }
.subject-project .agent-ability-add-icon {
  display: grid;
  flex: none;
  place-items: center;
  inline-size: 2rem;
  block-size: 2rem;
  border-radius: var(--project-radius-md);
  background: color-mix(in srgb, var(--project-highlight) 16%, var(--project-surface));
  color: var(--project-highlight);
  font-size: 1.25rem;
  font-weight: 500;
  line-height: 1;
}
.subject-project .agent-ability-add-heading h5 { margin: 0; font-size: 0.9375rem; font-weight: 650; letter-spacing: -0.01em; }
.subject-project .agent-ability-add-heading p { margin: 0.125rem 0 0; color: var(--project-muted); font-size: var(--project-font-size-secondary); }
.subject-project .agent-ability-add-count {
  display: inline-flex;
  flex: none;
  align-items: center;
  padding: 0.1875rem 0.5rem;
  border: var(--project-border-width) solid var(--project-border);
  border-radius: 999px;
  background: var(--project-surface);
  color: var(--project-muted);
  font-size: var(--project-font-size-caption);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.subject-project .agent-ability-add-fields {
  display: grid;
  grid-template-columns: minmax(0, 1.6fr) minmax(8rem, 0.8fr);
  gap: var(--project-space-3);
}
.subject-project .agent-ability-add-field { display: grid; gap: 0.375rem; min-inline-size: 0; }
.subject-project .agent-ability-add-label {
  color: var(--project-muted);
  font-size: var(--project-font-size-caption);
  font-weight: 650;
  letter-spacing: 0.02em;
}
.subject-project .agent-ability-add-field select { inline-size: 100%; min-inline-size: 0; max-inline-size: 100%; background: var(--project-surface); }
.subject-project .agent-ability-member-picker { display: grid; gap: var(--project-space-2); min-inline-size: 0; }
.subject-project .agent-ability-member-picker-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--project-space-2) var(--project-space-3);
  min-block-size: 1.875rem;
}
.subject-project .agent-ability-add-search {
  display: flex;
  align-items: center;
  gap: var(--project-space-2);
  inline-size: min(100%, 17rem);
  color: var(--project-muted);
  font-size: var(--project-font-size-caption);
}
.subject-project .agent-ability-add-search-label { flex: none; }
.subject-project .agent-ability-add-search input {
  inline-size: 100%;
  min-inline-size: 0;
  padding: 0.3125rem 0.625rem;
  border-color: var(--project-border);
  border-radius: 999px;
  background: var(--project-surface);
  font-size: var(--project-font-size-secondary);
}
.subject-project .agent-ability-add-search input::placeholder { color: var(--project-muted); opacity: 0.78; }
.subject-project .agent-ability-member-list {
  display: grid;
  gap: 0.375rem;
  max-block-size: 17rem;
  overflow: auto;
  padding: 0.125rem;
  scrollbar-gutter: stable;
}
.subject-project .agent-ability-member-choice {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: start;
  gap: var(--project-space-3);
  margin: 0;
  padding: 0.625rem 0.75rem;
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-md);
  background: var(--project-surface);
  color: var(--project-text);
  font-size: var(--project-font-size-body);
  cursor: pointer;
  transition: border-color 140ms ease, background 140ms ease, box-shadow 140ms ease;
}
.subject-project .agent-ability-member-choice:hover { border-color: var(--project-border-strong); background: var(--project-hover); }
.subject-project .agent-ability-member-choice[data-selected=true] {
  border-color: color-mix(in srgb, var(--project-highlight) 62%, var(--project-border));
  background: color-mix(in srgb, var(--project-highlight) 8%, var(--project-surface));
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--project-highlight) 26%, transparent);
}
.subject-project .agent-ability-member-choice input[type=radio] {
  appearance: none;
  display: grid;
  flex: none;
  place-content: center;
  inline-size: 1rem;
  block-size: 1rem;
  margin: 0.125rem 0 0;
  padding: 0;
  border: 1.5px solid var(--project-border-strong);
  border-radius: 50%;
  background: var(--project-surface);
  cursor: pointer;
  box-shadow: none;
}
.subject-project .agent-ability-member-choice input[type=radio]::before {
  inline-size: 0.5rem;
  block-size: 0.5rem;
  border-radius: 50%;
  background: var(--project-highlight);
  content: "";
  transform: scale(0);
  transition: transform 120ms ease;
}
.subject-project .agent-ability-member-choice input[type=radio]:checked { border-color: var(--project-highlight); }
.subject-project .agent-ability-member-choice input[type=radio]:checked::before { transform: scale(1); }
.subject-project .agent-ability-member-choice-body { display: grid; gap: 0.1875rem; min-inline-size: 0; }
.subject-project .agent-ability-member-choice-title { display: flex; flex-wrap: wrap; align-items: center; gap: var(--project-space-2); min-inline-size: 0; }
.subject-project .agent-ability-member-choice-title code {
  color: var(--project-text);
  font-family: var(--ghrah-ui-font-family-mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: var(--project-font-size-secondary);
  font-weight: 650;
  overflow-wrap: anywhere;
}
.subject-project .agent-ability-member-choice-title .project-status-chip { font-size: var(--project-font-size-caption); }
.subject-project .agent-ability-member-choice-description {
  display: -webkit-box;
  overflow: hidden;
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
  line-height: 1.45;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}
.subject-project .agent-ability-add-empty {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--project-space-2);
  padding: var(--project-space-3);
  border: var(--project-border-width) dashed var(--project-border-strong);
  border-radius: var(--project-radius-md);
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
}
.subject-project .agent-ability-add-empty p { margin: 0; overflow-wrap: anywhere; }
.subject-project .agent-ability-add-selection {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--project-space-3);
  margin-block-start: 0.125rem;
  padding: var(--project-space-3);
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-md);
  background: var(--project-surface);
}
.subject-project .agent-ability-add-actions {
  display: flex;
  flex: 0 1 auto;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: var(--project-space-2);
  margin-inline-start: auto;
}
.subject-project .agent-ability-add-selected { display: grid; flex: 1 1 16rem; gap: 0.25rem; min-inline-size: 0; }
.subject-project .agent-ability-add-selected-label { color: var(--project-muted); font-size: var(--project-font-size-caption); font-weight: 650; letter-spacing: 0.02em; }
.subject-project .agent-ability-add-selected-title { display: flex; flex-wrap: wrap; align-items: center; gap: var(--project-space-2); min-inline-size: 0; }
.subject-project .agent-ability-add-selected-title code {
  color: var(--project-text);
  font-family: var(--ghrah-ui-font-family-mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: var(--project-font-size-secondary);
  font-weight: 650;
  overflow-wrap: anywhere;
}
.subject-project .agent-ability-member-description {
  margin: 0;
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.subject-project .agent-ability-add-submit {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  gap: 0.375rem;
  padding-inline: 0.875rem;
  border-color: var(--project-accent);
  background: var(--project-accent);
  color: var(--project-on-accent);
  font-weight: 650;
  cursor: pointer;
}
.subject-project .agent-ability-add-submit:hover:not(:disabled) { filter: brightness(1.06); }
.subject-project .agent-ability-add-whole {
  border-color: var(--project-border-strong);
  background: var(--project-surface);
  color: var(--project-text);
}
@container (max-width: 34rem) {
  .subject-project .agent-ability-add-fields { grid-template-columns: minmax(0, 1fr); }
  .subject-project .agent-ability-add-selection { align-items: stretch; }
  .subject-project .agent-ability-add-submit { inline-size: 100%; }
  .subject-project .agent-ability-add-actions { inline-size: 100%; margin-inline-start: 0; }
}
.subject-project .project-agent-usage-options { display: flex; flex-wrap: wrap; gap: var(--project-space-2); align-items: end; }
.subject-project .project-agent-usage-counts {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(7rem, 1fr)); gap: var(--project-space-2);
  margin: 0; padding: var(--project-space-2) 0; overflow-wrap: anywhere;
}
.subject-project .project-agent-usage-counts dd { margin: 0; font-weight: 650; font-variant-numeric: tabular-nums; }
.subject-project .project-agent-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-items: start;
  gap: var(--project-space-4);
}
.subject-project :where(.project-agent-directory, .project-agent-filters, .project-agent-cards) {
  display: grid;
  gap: 0.625rem;
  min-inline-size: 0;
}
.subject-project .project-agent-directory > button { justify-self: start; }
.subject-project .project-agent-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.subject-project .project-agent-filters > label:first-child { grid-column: 1 / -1; }
.subject-project .project-agent-cards {
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 17rem), 1fr));
  list-style: none;
  padding: 0;
  margin: 0;
}
.subject-project .project-agent-card button {
  display: grid;
  grid-template-columns: 2.5rem minmax(0, 1fr) auto;
  align-items: start;
  gap: var(--ghrah-ui-space-text-6, 0.75em);
  inline-size: 100%;
  block-size: 100%;
  padding: var(--ghrah-ui-space-text-6, 0.75em);
  text-align: start;
  background: var(--project-surface);
  border-color: var(--project-border);
}
.subject-project .project-agent-card button:hover { background: var(--project-hover); }
.subject-project .project-agent-card button[aria-expanded=true] {
  background: var(--project-field);
  border-color: var(--project-accent);
}
.subject-project .project-agent-tile {
  display: grid;
  place-items: center;
  aspect-ratio: 1;
  border-radius: var(--project-radius-md);
  background: var(--project-hover);
  color: var(--project-text);
  font-size: 0.8125rem;
  font-weight: 700;
}
.subject-project .project-agent-card-content {
  display: grid;
  gap: var(--ghrah-ui-space-text-3, 0.375em);
  overflow-wrap: anywhere;
}
.subject-project .project-agent-card-description {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow: hidden;
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
}
.subject-project .project-agent-card .project-status-chip { font-size: var(--project-font-size-caption); }
.subject-project .project-agent-chevron { color: var(--project-muted); }
.subject-project .project-agent-card button[aria-expanded=true] .project-agent-chevron { rotate: 180deg; }
.subject-project .project-agent-detail {
  display: grid;
  grid-row: 1;
  min-inline-size: 0;
  gap: var(--project-space-4);
  overflow-wrap: anywhere;
}
.subject-project :where(.project-agent-block, .project-agent-stack, .project-agent-subsection) {
  display: grid;
  min-inline-size: 0;
  justify-items: start;
  gap: var(--project-space-3);
}
.subject-project .project-agent-stack { justify-items: stretch; }
.subject-project .project-agent-block {
  padding: var(--project-space-4);
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-lg);
  background: var(--project-surface);
}
.subject-project :where(.agent-ability-package, .project-agent-stack, .project-agent-subsection, .project-agent-block-head) {
  justify-self: stretch;
}
.subject-project .project-agent-block-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--project-space-2);
}
.subject-project .project-agent-subsection {
  border-block-start: var(--project-border-width) solid var(--project-border);
  padding-block-start: var(--project-space-3);
}
.subject-project .project-agent-config-form {
  display: grid;
  justify-self: stretch;
  min-inline-size: 0;
  box-sizing: border-box;
  grid-template-columns: minmax(0, 1fr);
  inline-size: min(100%, 58rem);
}
.subject-project fieldset.project-agent-config-form { margin-inline: 0; }
.subject-project .project-agent-config-form input { inline-size: min(100%, 28rem); }
.subject-project .project-agent-config-form textarea { inline-size: 100%; resize: vertical; }
.subject-project .project-agent-config-form button { justify-self: start; }
.subject-project .project-agent-branch-tools {
  min-inline-size: 0;
  margin: 0;
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-sm);
}
.subject-project .project-agent-branch-tools ul {
  display: grid;
  list-style: none;
  margin: 0;
  padding: 0;
}
.subject-project .project-agent-branch-tools li {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(8rem, 14rem);
  align-items: baseline;
  gap: var(--project-space-1) var(--project-space-3);
  padding: var(--project-space-2);
}
.subject-project .project-agent-branch-tools li + li { border-block-start: var(--project-border-width) solid var(--project-border); }
.subject-project .project-agent-branch-tools small { color: var(--project-muted); overflow-wrap: anywhere; }
.subject-project .project-agent-tool-choice {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--project-space-2);
  overflow-wrap: anywhere;
}
.subject-project .project-agent-tool-choice input[type=checkbox] { inline-size: auto; }
.subject-project .project-agent-tool-alias { display: grid; gap: var(--project-space-1); }
@media (max-width: 560px) {
  .subject-project .project-agent-branch-tools li { grid-template-columns: minmax(0, 1fr); }
}
.subject-project :where(.project-agent-identity, .project-agent-empty) { color: var(--project-muted); }
.subject-project :where(.project-agent-status, .project-agent-actions) {
  display: flex;
  flex-wrap: wrap;
  gap: 0.375rem;
}
.subject-project .project-agent-workspace li { grid-template-columns: minmax(0, 1fr); }
@container (min-width: 45rem) {
  .subject-project .project-agent-layout.is-detail-open {
    grid-template-columns: minmax(16rem, 24%) minmax(0, 1fr);
  }
  .subject-project .project-agent-detail { grid-column: 2; }
}
/* Agent 管理页 */
.subject-project .project-agent-panel-head {
  padding-block-end: var(--project-space-3);
  border-block-end: var(--project-border-width) solid var(--project-border);
}
.subject-project .project-agent-panel-head h3 {
  font-size: var(--ghrah-ui-font-size-page-title, 1.25rem);
  font-weight: 700;
}
.subject-project .project-agent-panel-head > button {
  border: var(--project-border-width) solid var(--project-border-strong);
  background: var(--project-surface);
  color: var(--project-text);
  font-weight: 600;
}
.subject-project .project-agent-panel-head > button:hover:enabled {
  border-color: var(--project-highlight);
  color: var(--project-highlight);
}
.subject-project .project-agent-panel button[type=submit] {
  border-color: transparent;
  background: var(--project-highlight);
  color: var(--project-on-highlight);
  font-weight: 600;
}
.subject-project .project-agent-panel button[type=submit]:hover:enabled {
  background: color-mix(in srgb, var(--project-highlight) 86%, #000);
}
.subject-project .project-agent-panel button[type=submit]:disabled { opacity: 0.45; }
.subject-project .project-agent-filters {
  padding: var(--project-space-3) var(--project-space-4);
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-lg);
}
.subject-project .project-agent-filters :is(input, select) { inline-size: 100%; }
.subject-project .project-agent-empty {
  padding: var(--project-space-4);
  border: var(--project-border-width) dashed var(--project-border-strong);
  border-radius: var(--project-radius-lg);
  text-align: center;
  font-size: var(--project-font-size-secondary);
}
.subject-project .project-path { max-inline-size: 100%; color: var(--project-muted); }
.subject-project :where(.project-management-views, .project-create-dialog) .project-error {
  margin-block: var(--project-space-2);
  color: var(--project-danger);
}
.subject-project .project-create-dialog {
  position: fixed;
  inset: 3.25rem auto auto 5rem;
  box-sizing: border-box;
  inline-size: min(22.5rem, calc(100% - 2rem));
  max-block-size: calc(100dvh - 4.25rem);
  margin: 0;
  padding: 0.875rem;
  overflow: auto;
  border: var(--project-border-width) solid var(--project-dialog-border);
  border-radius: 0.625rem;
  color: var(--project-text);
  background: var(--project-surface);
  box-shadow: 0 0.5rem 1.375rem rgb(31 37 51 / 12%);
}
.subject-project .project-create-dialog::backdrop { background: var(--project-dialog-overlay); }
.subject-project .project-create-header { margin-block-end: var(--project-space-3); }
.subject-project .project-create-header h2 { font-size: var(--project-font-size-body); }
.subject-project .project-create-header .project-close { padding: 0 0.375rem; border: 0; }
@container observer-view (width <= 48rem) {
  /* 键盘挤压或嵌入小窗口时允许整体滚动，工作区仍保留标签、消息和输入栏的空间。 */
  .subject-project {
    --project-avatar-size: 2.25rem;
    --project-rail-width: 3rem;
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: max-content max-content minmax(16rem, 1fr) max-content;
    overflow-y: auto;
  }
  .subject-project .project-navigation { grid-area: 2 / 1; }
  .subject-project .project-workspace { grid-area: 3 / 1; }
  .subject-project .project-profile { grid-area: 4 / 1; }
  .subject-project .project-rail, .subject-project .project-navigation {
    overflow: auto hidden;
    border-inline-end: 0;
    border-block-end: var(--project-border-width) solid var(--project-border);
  }
  .subject-project .project-rail { flex-direction: row; padding: 0 var(--project-space-2); }
  .subject-project .project-list { display: flex; inline-size: auto; }
  .subject-project .project-item {
    inline-size: 2.75rem;
    block-size: 2.75rem;
    margin: 0;
  }
  .subject-project .project-item::before {
    inset: auto 0.375rem 0;
    block-size: 0.125rem;
    inline-size: auto;
  }
  .subject-project .project-add { inline-size: var(--project-avatar-size); block-size: var(--project-avatar-size); }
  .subject-project .project-navigation-name { position: absolute; clip-path: inset(50%); }
  .subject-project .project-navigation ul { display: flex; inline-size: max-content; }
  .subject-project .subject-navigation-contents { flex-direction: row; align-items: center; }
  .subject-project .project-navigation-row { white-space: nowrap; }
  .subject-project .project-workspace { margin: 0; border: 0; border-radius: 0; }
  .subject-project .project-workspace-bar { min-block-size: 2.375rem; }
  .subject-project .project-create-dialog { inset: 0; margin: auto; max-block-size: calc(100dvh - 2rem); }
}
@container observer-view (width <= 48rem) and (height < 30rem) {
  .subject-project:not([data-borrowed]) {
    grid-template-columns: minmax(0, 1fr) minmax(0, 3fr);
    grid-template-rows: max-content minmax(16rem, 1fr) max-content;
  }
  .subject-project .project-navigation { grid-area: 1 / 2; }
  .subject-project .project-workspace { grid-area: 2 / 1 / 3 / -1; }
  .subject-project .project-profile { grid-area: 3 / 1 / 4 / -1; }
}

/* Room 管理页：标题、创建行与 Room 卡片 */
.subject-project .project-panel[aria-label="Room 管理"] {
  inline-size: min(100%, 60rem);
  margin-inline: auto;
  padding: var(--project-space-4);
  gap: 0;
}
.subject-project .project-panel[aria-label="Room 管理"] > h3 {
  margin: 0 0 var(--project-space-3);
  font-size: 1.25rem;
  font-weight: 700;
  letter-spacing: -0.01em;
}
.subject-project .project-panel[aria-label="Room 管理"] > form {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: end;
  gap: var(--project-space-2) var(--project-space-3);
  padding-block-end: var(--project-space-3);
  border-block-end: var(--project-border-width) solid var(--project-border);
}
.subject-project .project-panel[aria-label="Room 管理"] > form > label { min-inline-size: 0; }
.subject-project .project-panel[aria-label="Room 管理"] button[type=submit] {
  padding-inline: 1rem;
  border-color: var(--project-highlight);
  background: var(--project-highlight);
  color: var(--project-on-highlight);
  font-weight: 600;
  box-shadow: 0 0.375rem 1rem color-mix(in srgb, var(--project-highlight) 24%, transparent);
}
.subject-project .project-panel[aria-label="Room 管理"] button[type=submit]:hover:not(:disabled) {
  background: color-mix(in srgb, var(--project-highlight) 86%, #000);
}
.subject-project .project-panel[aria-label="Room 管理"] > .project-records { gap: 0; }
.subject-project .project-panel[aria-label="Room 管理"] > .project-records > li {
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: start;
  justify-items: stretch;
  gap: var(--project-space-2);
  padding-block: var(--project-space-4);
  border-block-start: var(--project-border-width) solid var(--project-border);
}
.subject-project .project-panel[aria-label="Room 管理"] > .project-records > li:first-child {
  padding-block-start: var(--project-space-3);
  border-block-start: 0;
}
.subject-project .project-panel[aria-label="Room 管理"] > .project-records > li > h4 {
  grid-area: 1 / 1;
  display: flex;
  align-items: center;
  gap: var(--project-space-2);
  margin: 0;
  font-size: 1rem;
  font-weight: 700;
  overflow-wrap: anywhere;
}
.subject-project .project-panel[aria-label="Room 管理"] > .project-records > li > h4::before {
  display: grid;
  flex: none;
  place-items: center;
  inline-size: 1.75rem;
  block-size: 1.75rem;
  border-radius: 0.5rem;
  background: color-mix(in srgb, var(--project-highlight) 16%, var(--project-surface));
  color: var(--project-highlight);
  content: "#";
  font-size: 0.8125rem;
  font-weight: 800;
}
.subject-project .project-panel[aria-label="Room 管理"] > .project-records > li > button {
  grid-area: 1 / 2;
  justify-self: end;
  align-self: center;
  padding: 0.25em 0.6em;
  border: 0;
  border-radius: var(--project-radius-md);
  background: transparent;
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
  cursor: pointer;
}
.subject-project .project-panel[aria-label="Room 管理"] > .project-records > li > button:hover {
  background: var(--project-hover);
  color: var(--project-text);
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor {
  grid-area: 2 / 1 / 3 / -1;
  display: grid;
  gap: var(--project-space-2);
  justify-items: stretch;
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor > form {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: end;
  gap: var(--project-space-2) var(--project-space-3);
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor > form > label { min-inline-size: 0; }
.subject-project .project-panel[aria-label="Room 管理"] .room-editor > details {
  padding-block-start: var(--project-space-1);
  border-block-start: var(--project-border-width) dashed var(--project-border);
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor > details > summary {
  display: flex;
  align-items: center;
  gap: 0.4em;
  padding-block: var(--project-space-1);
  color: var(--project-muted);
  cursor: pointer;
  font-size: var(--project-font-size-secondary);
  list-style: none;
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor > details > summary::-webkit-details-marker {
  display: none;
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor > details > summary::before {
  flex: none;
  inline-size: 0.375em;
  block-size: 0.375em;
  border-right: 1.5px solid currentColor;
  border-bottom: 1.5px solid currentColor;
  color: var(--project-muted);
  content: "";
  transform: rotate(-45deg);
  transition: transform 120ms ease;
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor > details[open] > summary::before {
  content: "";
  transform: rotate(45deg);
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor .project-records > li > button {
  padding: 0.2em 0.55em;
  border: 0;
  border-radius: var(--project-radius-md);
  background: transparent;
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
  cursor: pointer;
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor .project-records > li > button:hover {
  background: color-mix(in srgb, var(--project-danger) 10%, transparent);
  color: var(--project-danger);
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor .project-records > li {
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  padding-block: var(--project-space-1);
  border: 0;
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor > button {
  justify-self: start;
  padding: var(--ghrah-ui-space-text-3, 0.375em) var(--ghrah-ui-space-text-6, 0.75em);
  border: var(--project-border-width) solid color-mix(in srgb, var(--project-danger) 45%, var(--project-border));
  border-radius: var(--project-radius-md);
  background: transparent;
  color: var(--project-danger);
  font-size: var(--project-font-size-secondary);
  cursor: pointer;
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor > button:hover:not(:disabled) {
  background: color-mix(in srgb, var(--project-danger) 10%, transparent);
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor > p {
  justify-self: start;
  margin: 0;
  border-radius: 999px;
  padding: 0.2rem 0.6rem;
  background: color-mix(in srgb, var(--project-text) 8%, transparent);
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor:has(> p) > button {
  border-color: color-mix(in srgb, var(--project-highlight) 45%, var(--project-border));
  color: var(--project-highlight);
}
.subject-project .project-panel[aria-label="Room 管理"] .room-editor:has(> p) > button:hover:not(:disabled) {
  background: color-mix(in srgb, var(--project-highlight) 10%, transparent);
}

.subject-project[data-borrowed] { grid-template-columns: minmax(0, 1fr); grid-template-rows: minmax(0, 1fr); }
.subject-project[data-borrowed] > :is(.project-rail, .project-navigation, .project-profile),
.subject-project[data-borrowed] .project-workspace-bar { display: none; }
.subject-project[data-borrowed] > .project-workspace { grid-area: 1 / 1; grid-template-rows: minmax(0, 1fr); margin: 0; border: none; border-radius: 0; }
${agentCreationStyles}
${agentAbilityStyles}
`;
