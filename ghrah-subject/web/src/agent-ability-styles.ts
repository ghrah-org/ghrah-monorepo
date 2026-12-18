export const agentAbilityStyles = `
.subject-project .agent-ability-workbench {
  display: grid;
  gap: 0.875rem;
  min-inline-size: 0;
}
.subject-project .agent-ability-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 0.75rem 1rem;
  padding: 0;
  border: 0;
  background: transparent;
}
.subject-project .agent-ability-heading {
  display: grid;
  flex: 1 1 22rem;
  gap: 0.3rem;
  min-inline-size: 0;
}
.subject-project .agent-ability-heading-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.55rem;
}
.subject-project .agent-ability-heading h4 {
  margin: 0;
  color: var(--project-text);
  font-size: 1.125rem;
  font-weight: 700;
  letter-spacing: -0.02em;
  line-height: 1.3;
}
.subject-project .agent-ability-total-chip {
  display: inline-flex;
  align-items: center;
  padding: 0.12rem 0.5rem;
  border: 1px solid color-mix(in srgb, var(--project-highlight) 28%, var(--project-border));
  border-radius: 999px;
  background: color-mix(in srgb, var(--project-highlight) 9%, var(--project-surface));
  color: color-mix(in srgb, var(--project-highlight) 72%, var(--project-text));
  font-size: var(--project-font-size-caption);
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  line-height: 1.45;
  white-space: nowrap;
}
.subject-project .agent-ability-heading p {
  max-inline-size: 66ch;
  margin: 0;
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
  line-height: 1.55;
}
.subject-project .agent-ability-toolbar {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}
.subject-project .agent-ability-toolbar > button {
  appearance: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.35rem;
  min-block-size: 2rem;
  margin: 0;
  padding: 0.35rem 0.75rem;
  border: 1px solid var(--project-border-strong);
  border-radius: 0.5rem;
  background: var(--project-surface);
  color: var(--project-text);
  font: inherit;
  font-size: var(--project-font-size-secondary);
  font-weight: 650;
  line-height: 1.3;
  white-space: nowrap;
  cursor: pointer;
  transition: background 140ms ease, border-color 140ms ease, color 140ms ease;
}
.subject-project .agent-ability-toolbar > button:hover:not(:disabled) {
  border-color: var(--project-muted);
  background: var(--project-hover);
}
.subject-project .agent-ability-toolbar > .agent-ability-add-toggle {
  border-color: transparent;
  background: var(--project-highlight);
  color: var(--project-on-highlight);
}
.subject-project .agent-ability-toolbar > .agent-ability-add-toggle:hover:not(:disabled) {
  border-color: transparent;
  background: color-mix(in srgb, var(--project-highlight) 86%, var(--project-text));
}
.subject-project .agent-ability-toolbar > button > span[aria-hidden="true"] {
  font-size: 1rem;
  font-weight: 400;
  line-height: 1;
}
.subject-project .agent-ability-workbench .agent-ability-stats {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.625rem;
  margin: 0;
}
.subject-project .agent-ability-workbench .agent-ability-stat {
  position: relative;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  grid-template-rows: auto auto;
  align-items: center;
  column-gap: 0.7rem;
  row-gap: 0.05rem;
  overflow: hidden;
  padding: 0.7rem 0.875rem 0.7rem 1rem;
  border: 1px solid var(--project-border);
  border-radius: 0.6875rem;
  background: var(--project-surface);
}
.subject-project .agent-ability-stat::before {
  position: absolute;
  inset-block: 0;
  inset-inline-start: 0;
  inline-size: 3px;
  background: var(--project-border-strong);
  content: "";
}
.subject-project .agent-ability-stat[data-tone="authorized"]::before {
  background: var(--project-highlight);
}
.subject-project .agent-ability-stat[data-tone="visible"]::before {
  background: color-mix(in srgb, #2fa37b 72%, var(--project-muted));
}
.subject-project .agent-ability-stat dt {
  grid-column: 2;
  grid-row: 1;
  color: var(--project-muted);
  font-size: var(--project-font-size-caption);
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1.35;
}
.subject-project .agent-ability-stat dd {
  grid-column: 1;
  grid-row: 1 / span 2;
  margin: 0;
  color: var(--project-text);
  font-size: 1.55rem;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.025em;
  line-height: 1.1;
}
.subject-project .agent-ability-stat[data-tone="authorized"] dd {
  color: color-mix(in srgb, var(--project-highlight) 78%, var(--project-text));
}
.subject-project .agent-ability-stat[data-tone="visible"] dd {
  color: color-mix(in srgb, #2fa37b 65%, var(--project-text));
}
.subject-project .agent-ability-stat small {
  grid-column: 2;
  grid-row: 2;
  overflow: hidden;
  color: var(--project-muted);
  font-size: var(--project-font-size-caption);
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.subject-project .agent-ability-workbench .agent-ability-missing {
  display: grid;
  gap: 0.3rem;
  padding: 0.75rem 0.875rem;
  border: 1px solid color-mix(in srgb, var(--project-danger) 42%, var(--project-border));
  border-radius: 0.625rem;
  background: color-mix(in srgb, var(--project-danger) 8%, var(--project-surface));
  color: var(--project-text);
}
.subject-project .agent-ability-missing > strong {
  font-size: var(--project-font-size-secondary);
  font-weight: 700;
}
.subject-project .agent-ability-missing > p {
  margin: 0;
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
  line-height: 1.5;
}
.subject-project .agent-ability-workbench .agent-ability-missing ul {
  gap: 0.3rem;
  margin-top: 0.15rem;
}
.subject-project .agent-ability-missing li code {
  color: var(--project-danger);
  font-family: var(--ghrah-ui-font-family-mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: var(--project-font-size-caption);
  font-weight: 650;
}
.subject-project .agent-ability-workbench .agent-ability-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem 0.75rem;
  padding: 0.45rem;
  border: 1px solid var(--project-border);
  border-radius: 0.6875rem;
  background: color-mix(in srgb, var(--project-field) 42%, var(--project-surface));
}
.subject-project .agent-ability-workbench .agent-ability-search {
  position: relative;
  display: inline-flex;
  flex: 1 1 15rem;
  align-items: center;
  max-inline-size: 24rem;
  margin: 0;
  color: var(--project-muted);
}
.subject-project .agent-ability-search-label {
  position: absolute;
  inline-size: 1px;
  block-size: 1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}
.subject-project .agent-ability-search-icon {
  position: absolute;
  inset-block-start: 50%;
  inset-inline-start: 0.72rem;
  inline-size: 0.64rem;
  block-size: 0.64rem;
  border: 1.6px solid var(--project-muted);
  border-radius: 50%;
  pointer-events: none;
  transform: translateY(-56%);
}
.subject-project .agent-ability-search-icon::after {
  position: absolute;
  inset-block-end: -0.28rem;
  inset-inline-end: -0.28rem;
  inline-size: 0.36rem;
  block-size: 1.6px;
  border-radius: 1px;
  background: var(--project-muted);
  content: "";
  transform: rotate(45deg);
}
.subject-project .agent-ability-workbench .agent-ability-search input {
  inline-size: 100%;
  min-inline-size: 0;
  margin: 0;
  padding: 0.45rem 0.7rem 0.45rem 2rem;
  border: 1px solid var(--project-border);
  border-radius: 0.5rem;
  background: var(--project-surface);
  color: var(--project-text);
  font: inherit;
  font-size: var(--project-font-size-secondary);
  line-height: 1.4;
}
.subject-project .agent-ability-workbench .agent-ability-search input::placeholder {
  color: var(--project-muted);
  opacity: 0.78;
}
.subject-project .agent-ability-workbench .agent-ability-search input:focus-visible {
  border-color: var(--project-focus);
  outline: none;
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--project-focus) 24%, transparent);
}
.subject-project .agent-ability-filters {
  display: inline-flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.125rem;
  padding: 0.15rem;
  border: 1px solid var(--project-border);
  border-radius: 0.55rem;
  background: var(--project-field);
}
.subject-project .agent-ability-workbench .agent-ability-filter {
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 0.32rem;
  margin: 0;
  padding: 0.25rem 0.5rem;
  border: 1px solid transparent;
  border-radius: 0.4rem;
  background: transparent;
  color: var(--project-muted);
  font: inherit;
  font-size: var(--project-font-size-caption);
  font-weight: 650;
  line-height: 1.4;
  white-space: nowrap;
  cursor: pointer;
  transition: background 130ms ease, color 130ms ease;
}
.subject-project .agent-ability-workbench .agent-ability-filter:hover {
  color: var(--project-text);
}
.subject-project .agent-ability-workbench .agent-ability-filter[aria-pressed="true"] {
  border-color: var(--project-border);
  background: var(--project-surface);
  color: var(--project-text);
  box-shadow: 0 1px 2px rgb(0 0 0 / 12%);
}
.subject-project .agent-ability-filter-count {
  min-inline-size: 1.1rem;
  padding: 0 0.24rem;
  border-radius: 999px;
  background: color-mix(in srgb, var(--project-text) 8%, transparent);
  color: var(--project-muted);
  font-size: 0.6875rem;
  font-variant-numeric: tabular-nums;
  text-align: center;
}
.subject-project .agent-ability-filter[aria-pressed="true"] .agent-ability-filter-count {
  background: color-mix(in srgb, var(--project-highlight) 14%, transparent);
  color: color-mix(in srgb, var(--project-highlight) 72%, var(--project-text));
}
.subject-project .agent-ability-packages {
  display: grid;
  gap: 0.625rem;
  min-inline-size: 0;
}
.subject-project .agent-ability-workbench .agent-ability-package {
  overflow: hidden;
  border: 1px solid var(--project-border);
  border-radius: 0.75rem;
  background: var(--project-surface);
  box-shadow: 0 1px 2px rgb(0 0 0 / 8%);
}
.subject-project .agent-ability-workbench .agent-ability-package-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.45rem 0.75rem;
  padding: 0.55rem 0.75rem;
  border: 0;
  border-radius: 0;
  background: color-mix(in srgb, var(--project-field) 70%, var(--project-surface));
}
.subject-project .agent-ability-workbench .agent-ability-package-head > h5 {
  flex: 1 1 19rem;
  min-inline-size: 0;
  margin: 0;
  font-weight: inherit;
}
.subject-project .agent-ability-workbench .agent-ability-package-toggle {
  appearance: none;
  display: flex;
  align-items: center;
  gap: 0.625rem;
  inline-size: 100%;
  min-inline-size: 0;
  margin: 0;
  padding: 0;
  border: 0;
  border-radius: 0.45rem;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: start;
  cursor: pointer;
}
.subject-project .agent-ability-package-toggle:focus-visible {
  outline: 2px solid var(--project-focus);
  outline-offset: 3px;
}
.subject-project .agent-ability-monogram {
  display: grid;
  flex: none;
  place-items: center;
  inline-size: 1.875rem;
  block-size: 1.875rem;
  border: 1px solid color-mix(in srgb, var(--project-highlight) 26%, var(--project-border));
  border-radius: 0.5rem;
  background: color-mix(in srgb, var(--project-highlight) 14%, var(--project-surface));
  color: color-mix(in srgb, var(--project-highlight) 76%, var(--project-text));
  font-size: 0.8125rem;
  font-weight: 700;
  line-height: 1;
}
.subject-project .agent-ability-package-title {
  display: grid;
  flex: 1 1 auto;
  gap: 0.1rem;
  min-inline-size: 0;
}
.subject-project .agent-ability-package-title strong {
  color: var(--project-text);
  font-size: 0.875rem;
  font-weight: 650;
  letter-spacing: -0.005em;
  line-height: 1.35;
  overflow-wrap: anywhere;
}
.subject-project .agent-ability-package-title > span {
  color: var(--project-muted);
  font-size: var(--project-font-size-caption);
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.subject-project .agent-ability-chevron {
  flex: none;
  inline-size: 0.45rem;
  block-size: 0.45rem;
  margin-inline: 0.2rem 0.1rem;
  border-block-end: 1.5px solid var(--project-muted);
  border-inline-end: 1.5px solid var(--project-muted);
  transform: rotate(45deg);
  transition: transform 150ms ease;
}
.subject-project .agent-ability-package[data-collapsed="true"] .agent-ability-chevron {
  transform: rotate(-45deg);
}
.subject-project .agent-ability-workbench .agent-ability-package-actions {
  display: flex;
  flex: 0 1 auto;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 0.3rem 0.4rem;
  min-inline-size: 0;
}
.subject-project .agent-ability-workbench .agent-ability-version-switch {
  display: inline-flex;
  align-items: center;
  gap: 0.32rem;
  margin: 0;
  color: var(--project-muted);
  font-size: var(--project-font-size-caption);
  white-space: nowrap;
}
.subject-project .agent-ability-workbench .agent-ability-version-switch select {
  block-size: 1.8rem;
  max-inline-size: 9.5rem;
  margin: 0;
  padding: 0.15rem 0.4rem;
  border: 1px solid var(--project-border);
  border-radius: 0.4rem;
  background: var(--project-surface);
  color: var(--project-text);
  font: inherit;
  font-size: var(--project-font-size-caption);
  line-height: 1.3;
}
.subject-project .agent-ability-workbench .agent-ability-version-apply,
.subject-project .agent-ability-workbench .agent-ability-package-remove {
  appearance: none;
  min-block-size: 1.8rem;
  margin: 0;
  padding: 0.22rem 0.5rem;
  border: 1px solid var(--project-border);
  border-radius: 0.4rem;
  background: var(--project-surface);
  color: var(--project-text);
  font: inherit;
  font-size: var(--project-font-size-caption);
  font-weight: 600;
  line-height: 1.3;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color 130ms ease, background 130ms ease, color 130ms ease;
}
.subject-project .agent-ability-workbench .agent-ability-version-apply:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--project-highlight) 48%, var(--project-border));
  background: color-mix(in srgb, var(--project-highlight) 8%, var(--project-surface));
  color: color-mix(in srgb, var(--project-highlight) 72%, var(--project-text));
}
.subject-project .agent-ability-workbench .agent-ability-package-remove {
  border-color: transparent;
  background: transparent;
  color: var(--project-muted);
}
.subject-project .agent-ability-workbench .agent-ability-package-remove:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--project-danger) 34%, var(--project-border));
  background: color-mix(in srgb, var(--project-danger) 8%, transparent);
  color: var(--project-danger);
}
.subject-project .agent-ability-workbench .agent-ability-members {
  margin: 0;
  padding: 0;
  list-style: none;
}
.subject-project .agent-ability-workbench .agent-ability-members > li {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: start;
  justify-items: stretch;
  gap: 0.35rem 0.7rem;
  min-inline-size: 0;
  padding: 0.72rem 0.8rem;
  border-block-start: 1px solid var(--project-border);
  background: transparent;
  transition: background 130ms ease;
}
.subject-project .agent-ability-workbench .agent-ability-members > li[data-bound="true"] {
  background: color-mix(in srgb, var(--project-highlight) 4%, var(--project-surface));
}
.subject-project .agent-ability-workbench .agent-ability-members > li:hover {
  background: color-mix(in srgb, var(--project-field) 62%, var(--project-surface));
}
.subject-project .agent-ability-workbench .agent-ability-members > li[data-bound="true"]:hover {
  background: color-mix(in srgb, var(--project-highlight) 7%, var(--project-surface));
}
.subject-project .agent-ability-row-control {
  padding-block-start: 0.05rem;
}
.subject-project .agent-ability-workbench .agent-ability-switch {
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  margin: 0;
  padding: 0.2rem 0.32rem 0.2rem 0.24rem;
  border: 1px solid transparent;
  border-radius: 999px;
  background: transparent;
  color: var(--project-muted);
  font: inherit;
  font-size: 0.6875rem;
  font-weight: 650;
  line-height: 1.2;
  white-space: nowrap;
  cursor: pointer;
  transition: background 130ms ease, border-color 130ms ease;
}
.subject-project .agent-ability-switch:hover:not(:disabled):not(.is-readonly) {
  border-color: var(--project-border);
  background: var(--project-field);
}
.subject-project .agent-ability-switch.is-readonly {
  cursor: default;
}
.subject-project .agent-ability-switch:focus-visible {
  outline: 2px solid var(--project-focus);
  outline-offset: 1px;
}
.subject-project .agent-ability-switch-track {
  position: relative;
  display: inline-block;
  flex: none;
  inline-size: 1.75rem;
  block-size: 1rem;
  border-radius: 999px;
  background: var(--project-border-strong);
  transition: background 150ms ease;
}
.subject-project .agent-ability-switch-thumb {
  position: absolute;
  inset-block-start: 0.125rem;
  inset-inline-start: 0.125rem;
  inline-size: 0.75rem;
  block-size: 0.75rem;
  border-radius: 50%;
  background: color-mix(in srgb, var(--project-text) 78%, var(--project-surface));
  box-shadow: 0 1px 2px rgb(0 0 0 / 24%);
  transition: transform 150ms ease, background 150ms ease;
}
.subject-project .agent-ability-switch[aria-checked="true"] .agent-ability-switch-track,
.subject-project .agent-ability-switch[data-on="true"] .agent-ability-switch-track {
  background: var(--project-highlight);
}
.subject-project .agent-ability-switch[aria-checked="true"] .agent-ability-switch-thumb,
.subject-project .agent-ability-switch[data-on="true"] .agent-ability-switch-thumb {
  background: var(--project-on-highlight);
  transform: translateX(0.75rem);
}
.subject-project .agent-ability-switch[aria-checked="true"],
.subject-project .agent-ability-switch[data-on="true"] {
  color: color-mix(in srgb, var(--project-highlight) 76%, var(--project-text));
}
.subject-project .agent-ability-row-content {
  display: grid;
  gap: 0.22rem;
  min-inline-size: 0;
}
.subject-project .agent-ability-row-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.25rem 0.6rem;
  min-inline-size: 0;
}
.subject-project .agent-ability-row-title {
  display: flex;
  flex: 1 1 15rem;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.08rem 0.5rem;
  min-inline-size: 0;
}
.subject-project .agent-ability-row-name {
  color: var(--project-text);
  font-size: 0.875rem;
  font-weight: 650;
  letter-spacing: -0.005em;
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.subject-project .agent-ability-row-id {
  color: var(--project-muted);
  font-family: var(--ghrah-ui-font-family-mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: 0.6875rem;
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.subject-project .agent-ability-row-badges {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.25rem;
}
.subject-project .agent-ability-workbench .agent-ability-kind {
  display: inline-flex;
  align-items: center;
  padding: 0.06rem 0.36rem;
  border: 1px solid var(--project-border);
  border-radius: 0.3125rem;
  background: var(--project-field);
  color: var(--project-text);
  font-size: 0.6875rem;
  font-weight: 650;
  line-height: 1.4;
  white-space: nowrap;
}
.subject-project .agent-ability-workbench .agent-ability-kind[data-kind="operation"] {
  border-color: color-mix(in srgb, var(--project-highlight) 26%, var(--project-border));
  background: color-mix(in srgb, var(--project-highlight) 8%, var(--project-surface));
  color: color-mix(in srgb, var(--project-highlight) 70%, var(--project-text));
}
.subject-project .agent-ability-workbench .agent-ability-kind[data-kind="skill"] {
  border-color: color-mix(in srgb, #2fa37b 28%, var(--project-border));
  background: color-mix(in srgb, #2fa37b 8%, var(--project-surface));
  color: color-mix(in srgb, #2fa37b 68%, var(--project-text));
}
.subject-project .agent-ability-workbench .agent-ability-kind[data-kind="mcp"] {
  border-color: color-mix(in srgb, #c18133 30%, var(--project-border));
  background: color-mix(in srgb, #c18133 8%, var(--project-surface));
  color: color-mix(in srgb, #c18133 68%, var(--project-text));
}
.subject-project .agent-ability-visibility {
  display: inline-flex;
  align-items: center;
  gap: 0.28rem;
  padding: 0.06rem 0.3rem;
  color: var(--project-muted);
  font-size: 0.6875rem;
  font-weight: 600;
  line-height: 1.4;
  white-space: nowrap;
}
.subject-project .agent-ability-visibility::before {
  inline-size: 0.375rem;
  block-size: 0.375rem;
  border-radius: 50%;
  background: var(--project-border-strong);
  content: "";
}
.subject-project .agent-ability-visibility[data-visible="true"] {
  color: color-mix(in srgb, #2fa37b 68%, var(--project-text));
}
.subject-project .agent-ability-visibility[data-visible="true"]::before {
  background: color-mix(in srgb, #2fa37b 82%, var(--project-text));
  box-shadow: 0 0 0 2px color-mix(in srgb, #2fa37b 16%, transparent);
}
.subject-project .agent-ability-visibility[data-visible="false"] {
  border: 1px dashed var(--project-border-strong);
  border-radius: 0.3125rem;
}
.subject-project .agent-ability-visibility[data-visible="false"]::before {
  display: none;
}
.subject-project .agent-ability-version-badge {
  display: inline-flex;
  align-items: center;
  padding: 0.06rem 0.34rem;
  border: 1px solid var(--project-border);
  border-radius: 0.3125rem;
  background: var(--project-surface);
  color: var(--project-muted);
  font-family: var(--ghrah-ui-font-family-mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: 0.6875rem;
  line-height: 1.4;
  white-space: nowrap;
}
.subject-project .agent-ability-workbench .agent-ability-description {
  max-inline-size: 82ch;
  margin: 0.02rem 0 0;
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.subject-project .agent-ability-problem {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.15rem 0.45rem;
  margin: 0.15rem 0 0;
  color: var(--project-danger);
  font-size: var(--project-font-size-caption);
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.subject-project .agent-ability-problem strong {
  font-weight: 700;
  white-space: nowrap;
}
.subject-project .agent-ability-row-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.25rem 0.4rem;
  min-block-size: 1rem;
  margin-block-start: 0.08rem;
}
.subject-project .agent-ability-workbench .agent-ability-aliases {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.28rem;
  margin: 0;
  padding: 0;
  list-style: none;
}
.subject-project .agent-ability-alias {
  display: inline-flex;
  align-items: center;
  gap: 0.24rem;
  padding: 0.06rem 0.12rem 0.06rem 0.38rem;
  border: 1px solid var(--project-border);
  border-radius: 0.375rem;
  background: var(--project-field);
  font-size: var(--project-font-size-caption);
  line-height: 1.35;
}
.subject-project .agent-ability-alias-label {
  color: var(--project-muted);
  font-size: 0.6875rem;
}
.subject-project .agent-ability-alias code {
  color: var(--project-text);
  font-family: var(--ghrah-ui-font-family-mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: 0.6875rem;
  font-weight: 600;
}
.subject-project .agent-ability-workbench .agent-ability-alias button {
  appearance: none;
  display: grid;
  place-items: center;
  inline-size: 1rem;
  block-size: 1rem;
  margin: 0;
  padding: 0;
  border: 0;
  border-radius: 0.25rem;
  background: transparent;
  color: var(--project-muted);
  font: inherit;
  font-size: 0.85rem;
  line-height: 1;
  cursor: pointer;
}
.subject-project .agent-ability-workbench .agent-ability-alias button:hover:not(:disabled) {
  background: color-mix(in srgb, var(--project-danger) 12%, transparent);
  color: var(--project-danger);
}
.subject-project .agent-ability-fallback {
  color: var(--project-muted);
  font-size: 0.6875rem;
  line-height: 1.4;
  opacity: 0.85;
}
.subject-project .agent-ability-workbench .agent-ability-remove-member {
  appearance: none;
  align-self: start;
  margin: 0;
  padding: 0.2rem 0.4rem;
  border: 1px solid transparent;
  border-radius: 0.375rem;
  background: transparent;
  color: var(--project-muted);
  font: inherit;
  font-size: 0.6875rem;
  font-weight: 600;
  line-height: 1.35;
  white-space: nowrap;
  cursor: pointer;
  transition: color 130ms ease, background 130ms ease, border-color 130ms ease;
}
.subject-project .agent-ability-workbench .agent-ability-remove-member:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--project-danger) 32%, var(--project-border));
  background: color-mix(in srgb, var(--project-danger) 8%, transparent);
  color: var(--project-danger);
}
.subject-project .agent-ability-loading {
  margin: 0;
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
}
.subject-project .agent-ability-workbench > .agent-ability-empty {
  display: grid;
  justify-items: center;
  gap: 0.3rem;
  padding: 1.75rem 1rem;
  border: 1px dashed var(--project-border-strong);
  border-radius: 0.75rem;
  background: color-mix(in srgb, var(--project-field) 40%, var(--project-surface));
  text-align: center;
}
.subject-project .agent-ability-workbench > .agent-ability-empty strong {
  color: var(--project-text);
  font-size: 0.9375rem;
  font-weight: 650;
}
.subject-project .agent-ability-workbench > .agent-ability-empty p {
  max-inline-size: 42ch;
  margin: 0;
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
  line-height: 1.5;
}
.subject-project .agent-ability-workbench > .agent-ability-empty button {
  margin-block-start: 0.35rem;
  padding: 0.32rem 0.65rem;
  border: 1px solid var(--project-border-strong);
  border-radius: 0.45rem;
  background: var(--project-surface);
  color: var(--project-text);
  font: inherit;
  font-size: var(--project-font-size-secondary);
  font-weight: 600;
  cursor: pointer;
}
.subject-project .agent-ability-workbench > .agent-ability-empty button:hover {
  border-color: var(--project-highlight);
  color: color-mix(in srgb, var(--project-highlight) 72%, var(--project-text));
}
.subject-project .agent-ability-workbench .agent-ability-add {
  gap: 0.875rem;
  padding: 0.95rem;
  border: 1px solid color-mix(in srgb, var(--project-highlight) 28%, var(--project-border));
  border-radius: 0.75rem;
  background: color-mix(in srgb, var(--project-field) 52%, var(--project-surface));
  box-shadow: none;
}
.subject-project .agent-ability-workbench .agent-ability-add-heading {
  align-items: flex-start;
}
.subject-project .agent-ability-workbench .agent-ability-add-icon {
  inline-size: 1.8rem;
  block-size: 1.8rem;
  border: 1px solid color-mix(in srgb, var(--project-highlight) 26%, var(--project-border));
  border-radius: 0.52rem;
  background: color-mix(in srgb, var(--project-highlight) 12%, var(--project-surface));
  color: color-mix(in srgb, var(--project-highlight) 78%, var(--project-text));
  font-size: 1.15rem;
}
.subject-project .agent-ability-workbench .agent-ability-add-heading h5 {
  color: var(--project-text);
  font-size: 0.9375rem;
}
.subject-project .agent-ability-workbench .agent-ability-add-heading p {
  line-height: 1.5;
}
.subject-project .agent-ability-workbench .agent-ability-add-fields {
  gap: 0.625rem;
}
.subject-project .agent-ability-workbench .agent-ability-add-field {
  color: var(--project-muted);
  font-size: var(--project-font-size-caption);
}
.subject-project .agent-ability-workbench .agent-ability-add-field select {
  padding: 0.42rem 0.58rem;
  border-color: var(--project-border-strong);
  border-radius: 0.5rem;
  color: var(--project-text);
  font-size: var(--project-font-size-secondary);
}
.subject-project .agent-ability-workbench .agent-ability-member-list {
  grid-template-columns: repeat(auto-fill, minmax(15rem, 1fr));
  gap: 0.5rem;
  max-block-size: 16rem;
  padding: 0.125rem;
}
.subject-project .agent-ability-workbench .agent-ability-member-choice {
  gap: 0.55rem;
  padding: 0.55rem 0.65rem;
  border-radius: 0.55rem;
}
.subject-project .agent-ability-workbench .agent-ability-add-selection {
  padding: 0.75rem;
  border-radius: 0.55rem;
}
.subject-project .agent-ability-workbench .agent-ability-add-submit {
  padding-block: 0.4rem;
  border-color: var(--project-highlight);
  border-radius: 0.5rem;
  background: var(--project-highlight);
  color: var(--project-on-highlight);
  font-size: var(--project-font-size-secondary);
  font-weight: 650;
  box-shadow: none;
}
.subject-project .agent-ability-workbench .agent-ability-add-submit:hover:not(:disabled) {
  background: color-mix(in srgb, var(--project-highlight) 86%, var(--project-text));
  filter: none;
}
.subject-project .agent-ability-workbench .agent-ability-add-whole {
  border-color: var(--project-border-strong);
  background: var(--project-surface);
  color: var(--project-text);
}
.subject-project .agent-ability-workbench .agent-ability-add-whole:hover:not(:disabled) {
  border-color: var(--project-muted);
  background: var(--project-hover);
}
.subject-project .agent-branch-policy {
  display: grid;
  gap: 0.5rem;
  padding: 0.7rem 0.8rem;
  border: 1px solid var(--project-border);
  border-radius: 0.65rem;
  background: color-mix(in srgb, var(--project-field) 45%, var(--project-surface));
}
.subject-project .agent-branch-policy > label {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem 0.65rem;
  color: var(--project-text);
  font-size: var(--project-font-size-secondary);
  font-weight: 600;
}
.subject-project .agent-branch-policy > label select {
  flex: 1 1 12rem;
  min-inline-size: 0;
  max-inline-size: 22rem;
  padding: 0.35rem 0.55rem;
  border: 1px solid var(--project-border-strong);
  border-radius: 0.45rem;
  background: var(--project-surface);
  color: var(--project-text);
  font: inherit;
  font-size: var(--project-font-size-secondary);
}
.subject-project .agent-branch-policy-note {
  margin: 0;
  padding-inline-start: 0.7rem;
  border-inline-start: 2px solid color-mix(in srgb, var(--project-highlight) 55%, var(--project-border));
  color: var(--project-muted);
  font-size: var(--project-font-size-secondary);
  line-height: 1.55;
}
.subject-project .project-agent-branch-tools {
  display: grid;
  gap: 0.55rem;
  margin: 0;
  padding: 0.8rem 0.875rem;
  border: 1px solid color-mix(in srgb, var(--project-highlight) 30%, var(--project-border));
  border-radius: 0.75rem;
  background: color-mix(in srgb, var(--project-highlight) 4%, var(--project-surface));
}
.subject-project .project-agent-branch-tools > legend {
  padding: 0 0.35rem;
  color: var(--project-text);
  font-size: var(--project-font-size-secondary);
  font-weight: 650;
}
.subject-project .agent-branch-tools-hint {
  margin: 0;
  color: var(--project-muted);
  font-size: var(--project-font-size-caption);
  line-height: 1.55;
}
@container (max-width: 40rem) {
  .subject-project .agent-ability-workbench .agent-ability-search { max-inline-size: none; flex-basis: 100%; }
  .subject-project .agent-ability-workbench .agent-ability-filters { inline-size: 100%; overflow-x: auto; }
  .subject-project .agent-ability-workbench .agent-ability-member-list { grid-template-columns: minmax(0, 1fr); }
}
@container (max-width: 34rem) {
  .subject-project .agent-ability-workbench .agent-ability-stats { grid-template-columns: minmax(0, 1fr); }
  .subject-project .agent-ability-workbench .agent-ability-members > li { grid-template-columns: auto minmax(0, 1fr); }
  .subject-project .agent-ability-workbench .agent-ability-row-control { grid-column: 1; grid-row: 1; }
  .subject-project .agent-ability-workbench .agent-ability-row-content { grid-column: 2; grid-row: 1; }
  .subject-project .agent-ability-workbench .agent-ability-remove-member { grid-column: 2; grid-row: 2; justify-self: start; }
  .subject-project .agent-ability-workbench .agent-ability-package-actions { justify-content: flex-start; }
}
`;
