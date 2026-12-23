/** 质检工作区样式全部限定在模块根类下，不覆盖宿主或其他实例能力。 */
export const qualityStyles = `
.quality-workbench {
  --q-bg: var(--project-surface, #111213);
  --q-panel: var(--project-panel, #18191b);
  --q-panel-soft: color-mix(in srgb, var(--q-panel) 72%, var(--q-bg));
  --q-line: var(--project-border, #2b2c30);
  --q-line-soft: color-mix(in srgb, var(--q-line) 64%, transparent);
  --q-text: var(--project-text, #f1f0ee);
  --q-muted: var(--project-muted, #999ca3);
  --q-faint: #747780;
  --q-accent: var(--project-highlight, #6b78ff);
  --q-teal: #56c7bd;
  --q-green: #58d1a5;
  --q-amber: #e6bd62;
  --q-red: #f18e7e;
  --q-focus: var(--project-focus, #8c96ff);
  position: relative;
  display: flex;
  inline-size: 100%;
  block-size: 100%;
  min-inline-size: 0;
  min-block-size: 0;
  overflow: hidden;
  background: var(--q-bg);
  color: var(--q-text);
  font: inherit;
  font-size: 0.875rem;
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
  box-sizing: border-box;
}
.quality-workbench *, .quality-workbench *::before, .quality-workbench *::after { box-sizing: border-box; }
.quality-workbench button, .quality-workbench input, .quality-workbench select, .quality-workbench textarea { font: inherit; }
.quality-workbench button { color: inherit; }
.quality-workbench button:focus-visible, .quality-workbench input:focus-visible,
.quality-workbench select:focus-visible, .quality-workbench [tabindex]:focus-visible {
  outline: 2px solid var(--q-focus);
  outline-offset: 2px;
}
.quality-workbench svg { flex: none; }
.quality-sidebar {
  display: flex;
  flex: 0 0 14.5rem;
  flex-direction: column;
  min-block-size: 0;
  padding: 1.375rem 1rem 1.25rem;
  overflow: hidden auto;
  border-inline-end: 1px solid var(--q-line-soft);
}
.quality-side-head { display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; padding-inline-end: 0.25rem; }
.quality-side-head h2 { margin: 0; font-size: 1.07rem; font-weight: 750; letter-spacing: 0.01em; }
.quality-new-button, .quality-primary-button {
  display: inline-flex; align-items: center; justify-content: center; gap: 0.375rem;
  border: 1px solid transparent; border-radius: 0.6rem; cursor: pointer;
  transition: transform 130ms ease, filter 130ms ease, border-color 130ms ease, background 130ms ease;
}
.quality-new-button {
  flex: none; padding: 0.34rem 0.64rem; border-radius: 0.55rem;
  background: linear-gradient(180deg, color-mix(in srgb, var(--q-accent) 88%, #a6afff), color-mix(in srgb, var(--q-accent) 86%, #4654d6));
  color: #fbfbff; font-size: 0.75rem; font-weight: 700;
  box-shadow: inset 0 1px 0 rgb(255 255 255 / 24%), 0 0.3rem 0.8rem rgb(58 70 200 / 22%);
}
.quality-new-button:hover, .quality-primary-button:hover { filter: brightness(1.09); }
.quality-new-button:disabled, .quality-primary-button:disabled { cursor: not-allowed; filter: saturate(0.5); opacity: 0.58; }
.quality-primary-button { min-block-size: 2.3rem; padding: 0.45rem 0.95rem; background: linear-gradient(180deg, #6571ff, #5360ed); color: #fff; font-weight: 700; font-size: 0.83rem; box-shadow: inset 0 1px 0 rgb(255 255 255 / 22%), 0 0.45rem 1.1rem rgb(71 82 220 / 22%); }
.quality-primary-button svg, .quality-new-button svg { inline-size: 0.95rem; block-size: 0.95rem; }
.quality-secondary-button { display: inline-flex; align-items: center; justify-content: center; gap: 0.4rem; min-block-size: 2.05rem; padding: 0.35rem 0.75rem; border: 1px solid var(--q-line); border-radius: 0.55rem; background: color-mix(in srgb, var(--q-panel) 75%, transparent); color: var(--q-text); cursor: pointer; font-size: 0.78rem; font-weight: 650; transition: background 130ms ease, border-color 130ms ease; }
.quality-secondary-button:hover:not(:disabled) { border-color: color-mix(in srgb, var(--q-teal) 42%, var(--q-line)); background: color-mix(in srgb, var(--q-teal) 7%, var(--q-panel)); }
.quality-secondary-button:disabled { opacity: 0.55; cursor: not-allowed; }
.quality-secondary-button svg { inline-size: 0.95rem; block-size: 0.95rem; }
.quality-danger-button { color: var(--q-red); border-color: color-mix(in srgb, var(--q-red) 38%, var(--q-line)); }
.quality-danger-button:hover:not(:disabled) { border-color: color-mix(in srgb, var(--q-red) 65%, var(--q-line)); background: color-mix(in srgb, var(--q-red) 8%, var(--q-panel)); }
.quality-side-kicker { margin: 1.1rem 0 0.35rem; color: var(--q-faint); font-size: 0.7rem; font-weight: 700; letter-spacing: 0.08em; }
.quality-filters { display: flex; flex-direction: column; gap: 0.16rem; margin: 0; padding: 0; list-style: none; }
.quality-filter {
  display: flex; align-items: center; gap: 0.55rem; inline-size: 100%;
  min-block-size: 2.15rem; padding: 0.42rem 0.68rem; border: 1px solid transparent; border-radius: 0.6rem;
  background: transparent; color: var(--q-muted); cursor: pointer; text-align: left; font-size: 0.82rem; font-weight: 560;
  transition: background 120ms ease, color 120ms ease, border-color 120ms ease;
}
.quality-filter:hover { color: var(--q-text); background: color-mix(in srgb, var(--q-panel) 72%, transparent); }
.quality-filter[aria-current="true"] { color: var(--q-text); border-color: color-mix(in srgb, var(--q-teal) 30%, var(--q-line)); background: linear-gradient(90deg, color-mix(in srgb, var(--q-teal) 12%, var(--q-panel)), color-mix(in srgb, var(--q-panel) 68%, transparent)); font-weight: 700; box-shadow: inset 2px 0 0 color-mix(in srgb, var(--q-teal) 82%, var(--q-accent)); }
.quality-filter-mark { display: inline-grid; place-items: center; inline-size: 1.05rem; block-size: 1.05rem; flex: none; }
.quality-dot { inline-size: 0.36rem; block-size: 0.36rem; border-radius: 999px; background: #8e93a0; box-shadow: 0 0 0 2px color-mix(in srgb, #8e93a0 9%, transparent); }
.quality-dot[data-tone="info"] { background: var(--q-accent); box-shadow: 0 0 0 2px color-mix(in srgb, var(--q-accent) 11%, transparent); }
.quality-dot[data-tone="success"] { background: var(--q-green); box-shadow: 0 0 0 2px color-mix(in srgb, var(--q-green) 10%, transparent); }
.quality-dot[data-tone="warning"] { background: var(--q-amber); box-shadow: 0 0 0 2px color-mix(in srgb, var(--q-amber) 10%, transparent); }
.quality-dot[data-tone="danger"] { background: var(--q-red); box-shadow: 0 0 0 2px color-mix(in srgb, var(--q-red) 10%, transparent); }
.quality-side-foot { display: flex; gap: 0.5rem; align-items: flex-start; margin-block-start: auto; padding: 1rem 0.45rem 0; color: var(--q-muted); font-size: 0.72rem; line-height: 1.65; }
.quality-side-foot::before { content: ""; position: absolute; inline-size: 0; block-size: 0; }
.quality-side-foot svg { inline-size: 1rem; block-size: 1rem; margin-block-start: 0.13rem; color: var(--q-teal); }
.quality-side-foot strong { display: block; color: var(--q-text); font-weight: 700; }
.quality-side-foot p { margin: 0.1rem 0 0; }
.quality-workspace { display: flex; flex: 1 1 auto; flex-direction: column; min-inline-size: 0; min-block-size: 0; }
.quality-topbar { display: flex; flex: none; align-items: center; justify-content: space-between; gap: 1rem; min-block-size: 3.2rem; padding: 0 1.55rem; border-block-end: 1px solid var(--q-line-soft); }
.quality-topbar h1 { margin: 0; font-size: 0.9rem; font-weight: 750; letter-spacing: 0.01em; }
.quality-topbar-meta { display: inline-flex; align-items: center; gap: 0.45rem; color: var(--q-faint); font-size: 0.7rem; }
.quality-topbar-meta svg { inline-size: 0.9rem; block-size: 0.9rem; }
.quality-scroll { flex: 1 1 auto; min-block-size: 0; overflow: hidden auto; scrollbar-gutter: stable; }
.quality-page { inline-size: min(100% - 3.75rem, 74rem); margin-inline: auto; padding-block: 1.9rem 2.8rem; }
.quality-eyebrow { display: inline-flex; align-items: center; gap: 0.38rem; margin: 0 0 0.48rem; color: var(--q-teal); font-size: 0.72rem; font-weight: 650; letter-spacing: 0.035em; }
.quality-eyebrow svg { inline-size: 0.86rem; block-size: 0.86rem; }
.quality-back { display: inline-flex; align-items: center; gap: 0.35rem; margin: 0 0 1.45rem; padding: 0; border: 0; background: none; color: var(--q-muted); cursor: pointer; font-size: 0.76rem; }
.quality-back:hover { color: var(--q-text); }
.quality-back svg { inline-size: 0.95rem; block-size: 0.95rem; }
.quality-hero { display: flex; align-items: flex-start; justify-content: space-between; gap: 1.5rem; margin-block-end: 1.65rem; }
.quality-hero h2 { margin: 0; font-size: clamp(1.55rem, 2.1vw, 2rem); font-weight: 780; letter-spacing: -0.025em; line-height: 1.25; }
.quality-hero p { max-inline-size: 44rem; margin: 0.55rem 0 0; color: var(--q-muted); font-size: 0.82rem; line-height: 1.75; }
.quality-hero-actions { display: flex; flex: none; flex-wrap: wrap; justify-content: flex-end; gap: 0.55rem; padding-block-start: 0.15rem; }
.quality-pipeline { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); margin: 0 0 1.8rem; padding: 0.78rem 0.55rem; border: 1px solid var(--q-line-soft); border-radius: 0.8rem; background: color-mix(in srgb, var(--q-panel) 56%, var(--q-bg)); list-style: none; }
.quality-pipeline li { display: flex; align-items: center; gap: 0.7rem; min-inline-size: 0; padding: 0.28rem 0.85rem; border-inline-start: 1px solid var(--q-line-soft); }
.quality-pipeline li:first-child { border-inline-start: 0; }
.quality-step-number { display: grid; flex: none; place-items: center; inline-size: 1.6rem; block-size: 1.6rem; border: 1px solid color-mix(in srgb, var(--q-accent) 32%, var(--q-line)); border-radius: 0.42rem; background: color-mix(in srgb, var(--q-accent) 9%, var(--q-panel)); color: #aeb7ff; font-size: 0.72rem; font-weight: 700; }
.quality-step-number[data-final="true"] { border-color: color-mix(in srgb, var(--q-teal) 32%, var(--q-line)); background: color-mix(in srgb, var(--q-teal) 9%, var(--q-panel)); color: var(--q-teal); }
.quality-step-copy { min-inline-size: 0; }
.quality-step-copy strong { display: block; font-size: 0.79rem; font-weight: 700; }
.quality-step-copy small { display: block; margin-block-start: 0.13rem; color: var(--q-muted); font-size: 0.67rem; white-space: nowrap; }
.quality-section-head { display: flex; align-items: baseline; gap: 0.65rem; margin: 0 0 0.8rem; }
.quality-section-head h3 { margin: 0; font-size: 0.87rem; font-weight: 750; }
.quality-section-head span { color: var(--q-faint); font-size: 0.72rem; }
.quality-card { border: 1px solid var(--q-line-soft); border-radius: 0.8rem; background: color-mix(in srgb, var(--q-panel) 72%, var(--q-bg)); overflow: hidden; }
.quality-table-scroll { overflow-x: auto; }
.quality-table { inline-size: 100%; border-collapse: collapse; text-align: left; }
.quality-table th { padding: 0.72rem 0.95rem; border-block-end: 1px solid var(--q-line-soft); color: var(--q-faint); font-size: 0.68rem; font-weight: 600; white-space: nowrap; }
.quality-table th:first-child, .quality-table td:first-child { padding-inline-start: 1.08rem; }
.quality-table th:last-child, .quality-table td:last-child { padding-inline-end: 0.8rem; }
.quality-table td { padding: 0.68rem 0.95rem; border-block-end: 1px solid var(--q-line-soft); vertical-align: middle; font-size: 0.77rem; }
.quality-table tbody tr:last-child td { border-block-end: 0; }
.quality-table tbody tr { transition: background 120ms ease; }
.quality-table tbody tr:hover { background: color-mix(in srgb, var(--q-teal) 4%, transparent); }
.quality-row-button { display: contents; cursor: pointer; }
.quality-row-button td:first-child { border-start-start-radius: 0.45rem; border-end-start-radius: 0.45rem; }
.quality-object-cell { display: flex; align-items: center; gap: 0.58rem; min-inline-size: 0; }
.quality-object-icon { display: grid; flex: none; place-items: center; inline-size: 1.8rem; block-size: 1.8rem; border: 1px solid color-mix(in srgb, var(--q-teal) 26%, var(--q-line)); border-radius: 0.5rem; background: color-mix(in srgb, var(--q-teal) 6%, var(--q-panel)); color: var(--q-teal); }
.quality-object-icon svg { inline-size: 0.92rem; block-size: 0.92rem; }
.quality-object-icon[data-tone="danger"] { color: var(--q-red); border-color: color-mix(in srgb, var(--q-red) 26%, var(--q-line)); background: color-mix(in srgb, var(--q-red) 6%, var(--q-panel)); }
.quality-object-icon[data-tone="warning"] { color: var(--q-amber); border-color: color-mix(in srgb, var(--q-amber) 26%, var(--q-line)); background: color-mix(in srgb, var(--q-amber) 6%, var(--q-panel)); }
.quality-object-icon[data-tone="info"] { color: #aab1ff; border-color: color-mix(in srgb, var(--q-accent) 28%, var(--q-line)); background: color-mix(in srgb, var(--q-accent) 7%, var(--q-panel)); }
.quality-object-icon[data-tone="neutral"] { color: var(--q-muted); border-color: var(--q-line); background: var(--q-panel); }
.quality-object-copy { min-inline-size: 0; }
.quality-object-title { display: block; max-inline-size: 18rem; overflow: hidden; color: var(--q-text); font-weight: 680; text-overflow: ellipsis; white-space: nowrap; }
.quality-object-meta { display: block; margin-block-start: 0.18rem; color: var(--q-faint); font-size: 0.68rem; }
.quality-mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.93em; letter-spacing: -0.01em; }
.quality-badge { display: inline-flex; align-items: center; gap: 0.3rem; max-inline-size: 100%; padding: 0.12rem 0.5rem; border: 1px solid var(--q-line); border-radius: 999px; background: color-mix(in srgb, var(--q-panel) 76%, transparent); color: var(--q-muted); font-size: 0.69rem; font-weight: 650; line-height: 1.55; white-space: nowrap; }
.quality-badge::before { content: ""; inline-size: 0.31rem; block-size: 0.31rem; flex: none; border-radius: 999px; background: currentColor; }
.quality-badge[data-tone="success"] { color: var(--q-green); border-color: color-mix(in srgb, var(--q-green) 30%, var(--q-line)); background: color-mix(in srgb, var(--q-green) 7%, var(--q-panel)); }
.quality-badge[data-tone="danger"] { color: var(--q-red); border-color: color-mix(in srgb, var(--q-red) 30%, var(--q-line)); background: color-mix(in srgb, var(--q-red) 7%, var(--q-panel)); }
.quality-badge[data-tone="warning"] { color: var(--q-amber); border-color: color-mix(in srgb, var(--q-amber) 30%, var(--q-line)); background: color-mix(in srgb, var(--q-amber) 7%, var(--q-panel)); }
.quality-badge[data-tone="info"] { color: #a9b2ff; border-color: color-mix(in srgb, var(--q-accent) 32%, var(--q-line)); background: color-mix(in srgb, var(--q-accent) 8%, var(--q-panel)); }
.quality-badge.quality-policy-tag { color: var(--q-teal); border-color: color-mix(in srgb, var(--q-teal) 28%, var(--q-line)); background: color-mix(in srgb, var(--q-teal) 5%, var(--q-panel)); border-radius: 0.36rem; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-weight: 550; }
.quality-badge.quality-policy-tag::before { display: none; }
.quality-visually-hidden { position: absolute; inline-size: 1px; block-size: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0; }
.quality-field-error { margin: 0.15rem 0 0; color: var(--q-red); font-size: 0.69rem; line-height: 1.6; }
.quality-load-more { display: flex; flex-direction: column; align-items: center; gap: 0.35rem; padding: 0.75rem 1rem; border-block-start: 1px solid var(--q-line-soft); }
.quality-load-more .quality-spinner { display: inline-block; inline-size: 0.8rem; block-size: 0.8rem; border: 1.5px solid color-mix(in srgb, var(--q-teal) 25%, transparent); border-radius: 999px; border-block-start-color: var(--q-teal); animation: quality-spin 800ms linear infinite; }
.quality-chip[data-tone="warning"] { border-color: color-mix(in srgb, var(--q-amber) 26%, var(--q-line)); background: color-mix(in srgb, var(--q-amber) 5%, var(--q-panel)); color: var(--q-amber); }
.quality-ok-line .quality-spinner { display: inline-block; inline-size: 0.88rem; block-size: 0.88rem; flex: none; border: 1.5px solid color-mix(in srgb, var(--q-teal) 25%, transparent); border-radius: 999px; border-block-start-color: var(--q-teal); animation: quality-spin 800ms linear infinite; }
.quality-table tbody tr:focus-visible { outline: 2px solid var(--q-focus); outline-offset: -2px; border-radius: 0.45rem; }
.quality-status-stack { display: flex; flex-direction: column; align-items: flex-start; gap: 0.24rem; }
.quality-status-note { color: var(--q-faint); font-size: 0.66rem; }
.quality-advisor-cell { display: inline-flex; align-items: center; gap: 0.38rem; color: var(--q-muted); font-size: 0.74rem; white-space: nowrap; }
.quality-advisor-cell .quality-dot { inline-size: 0.31rem; block-size: 0.31rem; }
.quality-chevron { color: var(--q-faint); }
.quality-chevron svg { inline-size: 0.92rem; block-size: 0.92rem; }
.quality-footnote { margin: 0.78rem 0.2rem 0; color: var(--q-faint); font-size: 0.68rem; }
.quality-empty, .quality-state { display: grid; place-items: center; gap: 0.5rem; min-block-size: 11rem; padding: 1.8rem; color: var(--q-muted); text-align: center; font-size: 0.8rem; }
.quality-state { grid-template-columns: auto auto; justify-content: center; align-content: center; }
.quality-state .quality-spinner { inline-size: 1.05rem; block-size: 1.05rem; border-radius: 999px; border: 2px solid color-mix(in srgb, var(--q-teal) 25%, transparent); border-block-start-color: var(--q-teal); animation: quality-spin 800ms linear infinite; }
@keyframes quality-spin { to { transform: rotate(360deg); } }
.quality-alert { display: flex; align-items: flex-start; gap: 0.65rem; padding: 0.75rem 0.9rem; margin-block-end: 1rem; border: 1px solid color-mix(in srgb, var(--q-red) 32%, var(--q-line)); border-radius: 0.62rem; background: color-mix(in srgb, var(--q-red) 6%, var(--q-panel)); color: var(--q-red); font-size: 0.78rem; }
.quality-alert svg { inline-size: 1rem; block-size: 1rem; margin-block-start: 0.15rem; }
.quality-alert strong { display: block; color: var(--q-text); font-weight: 700; margin-block-end: 0.15rem; }
.quality-alert p { margin: 0; color: color-mix(in srgb, var(--q-red) 80%, var(--q-text)); overflow-wrap: anywhere; }
.quality-alert[data-tone="info"] { border-color: color-mix(in srgb, var(--q-teal) 30%, var(--q-line)); background: color-mix(in srgb, var(--q-teal) 5%, var(--q-panel)); color: var(--q-teal); }
.quality-alert[data-tone="info"] p { color: var(--q-muted); }
.quality-pager { display: flex; justify-content: center; margin-block-start: 1rem; }
.quality-form { display: flex; flex-direction: column; gap: 0.85rem; }
.quality-form-section { padding: 1.25rem 1.35rem 1.35rem; border: 1px solid var(--q-line-soft); border-radius: 0.85rem; background: color-mix(in srgb, var(--q-panel) 58%, var(--q-bg)); }
.quality-form-heading { display: flex; align-items: flex-start; gap: 0.68rem; margin-block-end: 1rem; }
.quality-form-heading .quality-step-number { inline-size: 1.65rem; block-size: 1.65rem; border-radius: 999px; }
.quality-form-heading h3 { margin: 0; font-size: 0.88rem; font-weight: 720; }
.quality-form-heading p { margin: 0.2rem 0 0; color: var(--q-muted); font-size: 0.72rem; line-height: 1.65; }
.quality-field-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.35fr); gap: 0.9rem; }
.quality-field { display: flex; flex-direction: column; gap: 0.38rem; min-inline-size: 0; margin-block-end: 0.85rem; }
.quality-field-grid .quality-field { margin-block-end: 0; }
.quality-field label { color: var(--q-muted); font-size: 0.72rem; font-weight: 620; }
.quality-field label strong { color: var(--q-red); margin-inline-start: 0.2rem; font-weight: 500; }
.quality-field-hint { margin: 0; color: var(--q-faint); font-size: 0.68rem; line-height: 1.6; }
.quality-input { inline-size: 100%; min-block-size: 2.5rem; padding: 0.55rem 0.75rem; border: 1px solid var(--q-line); border-radius: 0.55rem; background: color-mix(in srgb, var(--q-bg) 68%, var(--q-panel)); color: var(--q-text); font-size: 0.78rem; transition: border-color 130ms ease, box-shadow 130ms ease; }
.quality-input::placeholder { color: var(--q-faint); opacity: 0.82; }
.quality-input:hover { border-color: color-mix(in srgb, var(--q-teal) 30%, var(--q-line)); }
.quality-input:focus-visible { outline: none; border-color: color-mix(in srgb, var(--q-teal) 70%, var(--q-line)); box-shadow: 0 0 0 3px color-mix(in srgb, var(--q-teal) 11%, transparent); }
.quality-input[aria-invalid="true"] { border-color: color-mix(in srgb, var(--q-red) 65%, var(--q-line)); }
select.quality-input { appearance: auto; }
.quality-policy-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.85rem; }
.quality-policy-card { position: relative; display: flex; align-items: flex-start; gap: 0.68rem; min-inline-size: 0; padding: 0.95rem; border: 1px solid var(--q-line-soft); border-radius: 0.72rem; background: color-mix(in srgb, var(--q-panel) 62%, var(--q-bg)); cursor: pointer; transition: border-color 130ms ease, background 130ms ease; }
.quality-policy-card:hover { border-color: color-mix(in srgb, var(--q-teal) 30%, var(--q-line)); }
.quality-policy-card[data-selected="true"] { border-color: color-mix(in srgb, var(--q-teal) 68%, var(--q-line)); background: color-mix(in srgb, var(--q-teal) 4%, var(--q-panel)); box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--q-teal) 10%, transparent); }
.quality-policy-card input { position: absolute; opacity: 0; pointer-events: none; }
.quality-radio { display: grid; flex: none; place-items: center; inline-size: 0.94rem; block-size: 0.94rem; margin-block-start: 0.16rem; border: 1px solid var(--q-line); border-radius: 999px; background: var(--q-bg); }
.quality-policy-card[data-selected="true"] .quality-radio { border-color: var(--q-teal); }
.quality-policy-card[data-selected="true"] .quality-radio::after { content: ""; inline-size: 0.46rem; block-size: 0.46rem; border-radius: 999px; background: var(--q-teal); }
.quality-policy-copy { min-inline-size: 0; }
.quality-policy-title { display: flex; flex-wrap: wrap; align-items: center; gap: 0.45rem; color: var(--q-teal); font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.73rem; font-weight: 650; }
.quality-policy-mode { padding: 0.1rem 0.42rem; border: 1px solid var(--q-line); border-radius: 0.32rem; background: color-mix(in srgb, var(--q-panel) 70%, var(--q-bg)); color: var(--q-muted); font-family: inherit; font-size: 0.62rem; font-weight: 600; }
.quality-policy-card h4 { margin: 0.5rem 0 0.25rem; color: var(--q-text); font-size: 0.8rem; font-weight: 700; }
.quality-policy-card p { margin: 0; color: var(--q-muted); font-size: 0.71rem; line-height: 1.7; }
.quality-policy-meta { display: flex; flex-wrap: wrap; gap: 0.3rem 1rem; margin-block-start: 0.55rem; color: var(--q-faint); font-size: 0.65rem; }
.quality-policy-meta span::before { content: "· "; }
.quality-boundary { display: flex; gap: 0.68rem; margin-block-start: 0.9rem; padding: 0.72rem 0.85rem; border: 1px solid color-mix(in srgb, var(--q-teal) 18%, var(--q-line)); border-radius: 0.62rem; background: color-mix(in srgb, var(--q-teal) 3.5%, var(--q-panel)); color: var(--q-muted); font-size: 0.72rem; line-height: 1.65; }
.quality-boundary svg { inline-size: 1rem; block-size: 1rem; margin-block-start: 0.14rem; color: var(--q-teal); }
.quality-boundary strong { display: block; color: var(--q-text); font-weight: 650; }
.quality-form-footer { display: flex; align-items: center; justify-content: space-between; gap: 1rem; padding: 0.35rem 0.2rem 0; }
.quality-form-footer p { margin: 0; color: var(--q-faint); font-size: 0.7rem; line-height: 1.65; }
.quality-form-actions { display: flex; flex: none; gap: 0.55rem; }
.quality-detail-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; margin-block-end: 1.2rem; }
.quality-detail-title-row { display: flex; flex-wrap: wrap; align-items: center; gap: 0.6rem; }
.quality-detail-title-row h2 { margin: 0; overflow-wrap: anywhere; font-size: clamp(1.45rem, 2vw, 1.85rem); font-weight: 780; letter-spacing: -0.02em; line-height: 1.28; }
.quality-detail-meta { margin: 0.55rem 0 0; color: var(--q-faint); font-size: 0.7rem; line-height: 1.7; overflow-wrap: anywhere; }
.quality-detail-actions { display: flex; flex: none; flex-wrap: wrap; justify-content: flex-end; gap: 0.5rem; padding-block-start: 0.05rem; }
.quality-verdict-card { display: flex; align-items: flex-start; gap: 0.78rem; padding: 1rem 1.15rem; margin-block-end: 0.8rem; border: 1px solid var(--q-line); border-radius: 0.8rem; background: color-mix(in srgb, var(--q-panel) 68%, var(--q-bg)); }
.quality-verdict-card[data-tone="success"] { border-color: color-mix(in srgb, var(--q-green) 24%, var(--q-line)); background: linear-gradient(90deg, color-mix(in srgb, var(--q-green) 8%, var(--q-panel)), color-mix(in srgb, var(--q-panel) 65%, var(--q-bg))); }
.quality-verdict-card[data-tone="danger"] { border-color: color-mix(in srgb, var(--q-red) 26%, var(--q-line)); background: linear-gradient(90deg, color-mix(in srgb, var(--q-red) 8%, var(--q-panel)), color-mix(in srgb, var(--q-panel) 65%, var(--q-bg))); }
.quality-verdict-card[data-tone="warning"] { border-color: color-mix(in srgb, var(--q-amber) 28%, var(--q-line)); background: linear-gradient(90deg, color-mix(in srgb, var(--q-amber) 7%, var(--q-panel)), color-mix(in srgb, var(--q-panel) 65%, var(--q-bg))); }
.quality-verdict-icon { display: grid; flex: none; place-items: center; inline-size: 2.1rem; block-size: 2.1rem; margin-block-start: 0.1rem; border: 1px solid color-mix(in srgb, currentColor 24%, var(--q-line)); border-radius: 0.62rem; color: var(--q-muted); background: color-mix(in srgb, currentColor 8%, var(--q-panel)); }
.quality-verdict-icon svg { inline-size: 1.08rem; block-size: 1.08rem; }
.quality-verdict-card[data-tone="success"] .quality-verdict-icon { color: var(--q-green); }
.quality-verdict-card[data-tone="danger"] .quality-verdict-icon { color: var(--q-red); }
.quality-verdict-card[data-tone="warning"] .quality-verdict-icon { color: var(--q-amber); }
.quality-verdict-copy { min-inline-size: 0; }
.quality-verdict-line { display: flex; flex-wrap: wrap; align-items: center; gap: 0.45rem; color: var(--q-muted); font-size: 0.75rem; font-weight: 650; }
.quality-verdict-line strong { color: var(--q-text); font-weight: 750; }
.quality-verdict-card[data-tone="success"] .quality-verdict-line strong { color: var(--q-green); }
.quality-verdict-card[data-tone="danger"] .quality-verdict-line strong { color: var(--q-red); }
.quality-verdict-card[data-tone="warning"] .quality-verdict-line strong { color: var(--q-amber); }
.quality-verdict-code { color: var(--q-faint); font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.64rem; font-weight: 500; letter-spacing: 0.03em; }
.quality-verdict-card p { margin: 0.38rem 0 0; color: var(--q-text); font-size: 0.8rem; line-height: 1.7; }
.quality-reasons { display: flex; flex-wrap: wrap; gap: 0.35rem; margin-block-start: 0.55rem; }
.quality-meta-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0.72rem; margin-block-end: 0.8rem; }
.quality-meta-card { min-inline-size: 0; padding: 0.86rem 0.95rem; border: 1px solid var(--q-line-soft); border-radius: 0.7rem; background: color-mix(in srgb, var(--q-panel) 58%, var(--q-bg)); }
.quality-meta-card small { display: block; margin-block-end: 0.34rem; color: var(--q-faint); font-size: 0.66rem; }
.quality-meta-card strong { display: block; overflow: hidden; color: var(--q-text); font-size: 0.76rem; font-weight: 680; text-overflow: ellipsis; white-space: nowrap; }
.quality-meta-card span { display: block; margin-block-start: 0.28rem; overflow: hidden; color: var(--q-muted); font-size: 0.65rem; text-overflow: ellipsis; white-space: nowrap; }
.quality-report-section { margin-block-end: 1.25rem; }
.quality-report-section + .quality-report-section { margin-block-start: 1.25rem; }
.quality-report-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; margin-block-end: 0.68rem; }
.quality-report-header h3 { margin: 0; font-size: 0.87rem; font-weight: 750; }
.quality-report-header p { margin: 0.22rem 0 0; color: var(--q-muted); font-size: 0.71rem; line-height: 1.7; }
.quality-section-panel { padding: 0.95rem 1.05rem; border: 1px solid var(--q-line-soft); border-radius: 0.75rem; background: color-mix(in srgb, var(--q-panel) 58%, var(--q-bg)); }
.quality-ok-line { display: flex; align-items: center; gap: 0.55rem; color: var(--q-muted); font-size: 0.77rem; line-height: 1.65; }
.quality-ok-line svg { inline-size: 1rem; block-size: 1rem; color: var(--q-green); }
.quality-coverage-top { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; margin-block-end: 0.75rem; }
.quality-coverage-top h4 { margin: 0; font-size: 0.83rem; font-weight: 720; }
.quality-coverage-top p { margin: 0.2rem 0 0; color: var(--q-muted); font-size: 0.7rem; }
.quality-coverage-stats { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0.65rem; margin-block-end: 0.7rem; }
.quality-stat { padding: 0.52rem 0.68rem; border: 1px solid var(--q-line-soft); border-radius: 0.48rem; background: color-mix(in srgb, var(--q-bg) 36%, var(--q-panel)); font-size: 0.7rem; }
.quality-stat strong { margin-inline-end: 0.36rem; color: var(--q-text); font-size: 0.93rem; font-weight: 720; }
.quality-stat strong[data-nonzero="warn"] { color: var(--q-amber); }
.quality-stat span { color: var(--q-muted); }
.quality-chip { display: inline-flex; max-inline-size: 100%; align-items: center; gap: 0.32rem; padding: 0.18rem 0.5rem; border: 1px solid color-mix(in srgb, var(--q-green) 22%, var(--q-line)); border-radius: 0.38rem; background: color-mix(in srgb, var(--q-green) 5%, var(--q-panel)); color: var(--q-green); font-size: 0.67rem; overflow-wrap: anywhere; }
.quality-chip svg { inline-size: 0.76rem; block-size: 0.76rem; }
.quality-member-list { display: flex; flex-wrap: wrap; gap: 0.38rem; margin-block-start: 0.65rem; }
.quality-coverage-note { display: flex; align-items: flex-start; gap: 0.38rem; margin: 0.68rem 0 0; color: var(--q-faint); font-size: 0.67rem; line-height: 1.65; }
.quality-coverage-note svg { inline-size: 0.82rem; block-size: 0.82rem; margin-block-start: 0.15rem; }
.quality-coverage-note strong { color: var(--q-muted); font-weight: 600; }
.quality-limit-line { margin: 0.55rem 0 0; color: var(--q-faint); font-size: 0.65rem; line-height: 1.7; }
.quality-findings { display: flex; flex-direction: column; gap: 0.55rem; }
.quality-finding { padding: 0.72rem 0.82rem; border: 1px solid var(--q-line-soft); border-radius: 0.58rem; background: color-mix(in srgb, var(--q-bg) 34%, var(--q-panel)); }
.quality-finding[data-tone="danger"] { border-color: color-mix(in srgb, var(--q-red) 24%, var(--q-line)); }
.quality-finding[data-tone="warning"] { border-color: color-mix(in srgb, var(--q-amber) 23%, var(--q-line)); }
.quality-finding-head { display: flex; flex-wrap: wrap; align-items: center; gap: 0.45rem; margin-block-end: 0.48rem; }
.quality-finding-head strong { color: var(--q-muted); font-size: 0.68rem; font-weight: 550; }
.quality-finding-location { color: var(--q-faint); font-size: 0.67rem; overflow-wrap: anywhere; }
.quality-finding-explanation { margin: 0; color: var(--q-text); font-size: 0.77rem; line-height: 1.72; overflow-wrap: anywhere; }
.quality-finding-excerpt { margin: 0.55rem 0 0; padding: 0.55rem 0.65rem; max-block-size: 10rem; overflow: auto; border: 1px solid var(--q-line-soft); border-radius: 0.4rem; background: color-mix(in srgb, var(--q-bg) 76%, #000); color: var(--q-muted); font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.69rem; line-height: 1.65; white-space: pre-wrap; overflow-wrap: anywhere; }
.quality-finding-suggestion { display: flex; align-items: flex-start; gap: 0.38rem; margin: 0.55rem 0 0; color: var(--q-muted); font-size: 0.72rem; line-height: 1.7; }
.quality-finding-suggestion svg { inline-size: 0.82rem; block-size: 0.82rem; margin-block-start: 0.18rem; color: var(--q-teal); }
.quality-advisor-summary { margin: 0 0 0.65rem; color: var(--q-muted); font-size: 0.76rem; line-height: 1.72; }
.quality-advisor-meta { display: flex; flex-wrap: wrap; gap: 0.35rem 1rem; margin-block-start: 0.7rem; color: var(--q-faint); font-size: 0.67rem; }
.quality-progress-card { display: flex; align-items: flex-start; gap: 0.8rem; padding: 1.1rem 1.15rem; margin-block-end: 0.8rem; border: 1px solid color-mix(in srgb, var(--q-accent) 28%, var(--q-line)); border-radius: 0.8rem; background: color-mix(in srgb, var(--q-accent) 5%, var(--q-panel)); }
.quality-progress-card .quality-spinner { flex: none; inline-size: 1.25rem; block-size: 1.25rem; margin-block-start: 0.2rem; border-radius: 999px; border: 2px solid color-mix(in srgb, var(--q-accent) 24%, transparent); border-block-start-color: #9aa5ff; animation: quality-spin 800ms linear infinite; }
.quality-progress-card h3 { margin: 0; font-size: 0.88rem; font-weight: 720; }
.quality-progress-card p { margin: 0.25rem 0 0; color: var(--q-muted); font-size: 0.75rem; line-height: 1.7; }
.quality-cancel-confirm { display: flex; align-items: center; gap: 0.55rem; padding: 0.38rem 0.42rem 0.38rem 0.75rem; border: 1px solid color-mix(in srgb, var(--q-red) 33%, var(--q-line)); border-radius: 0.62rem; background: color-mix(in srgb, var(--q-red) 6%, var(--q-panel)); color: var(--q-red); font-size: 0.7rem; }
.quality-toast { position: absolute; inset-block-end: 1.05rem; inset-inline: 0; z-index: 5; display: flex; justify-content: center; pointer-events: none; }
.quality-toast > div { display: flex; align-items: center; gap: 0.45rem; max-inline-size: min(34rem, 88%); padding: 0.55rem 0.9rem; border: 1px solid var(--q-line); border-radius: 0.6rem; background: color-mix(in srgb, var(--q-panel) 94%, #000); color: var(--q-text); font-size: 0.75rem; box-shadow: 0 0.7rem 1.8rem rgb(0 0 0 / 26%); }
.quality-toast svg { inline-size: 0.95rem; block-size: 0.95rem; color: var(--q-teal); }
.quality-toast[data-tone="danger"] > div { border-color: color-mix(in srgb, var(--q-red) 35%, var(--q-line)); }
.quality-toast[data-tone="danger"] svg { color: var(--q-red); }
@media (max-width: 70rem) {
  .quality-page { inline-size: calc(100% - 2.5rem); }
  .quality-sidebar { flex-basis: 12.5rem; padding-inline: 0.8rem; }
  .quality-pipeline li { padding-inline: 0.55rem; gap: 0.5rem; }
  .quality-step-copy small { font-size: 0.62rem; }
}
@media (max-width: 58rem) {
  .quality-pipeline { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.55rem 0; }
  .quality-pipeline li:nth-child(3) { border-inline-start: 0; }
  .quality-policy-grid, .quality-meta-grid { grid-template-columns: minmax(0, 1fr); }
  .quality-hero { flex-direction: column; gap: 0.85rem; }
  .quality-hero-actions { justify-content: flex-start; }
  .quality-field-grid { grid-template-columns: minmax(0, 1fr); }
  .quality-form-footer { align-items: flex-start; flex-direction: column; }
  .quality-actions-wrap { flex-wrap: wrap; }
  .quality-detail-head { flex-direction: column; }
  .quality-detail-actions { justify-content: flex-start; }
}
@media (max-width: 44rem) {
  .quality-workbench { flex-direction: column; overflow: hidden auto; }
  .quality-sidebar { flex: none; inline-size: 100%; padding: 0.8rem 1rem; overflow: visible; border-inline-end: 0; border-block-end: 1px solid var(--q-line-soft); }
  .quality-side-kicker, .quality-side-foot { display: none; }
  .quality-filters { flex-direction: row; flex-wrap: nowrap; margin-block-start: 0.65rem; overflow-x: auto; gap: 0.3rem; }
  .quality-filter { inline-size: auto; flex: none; min-block-size: 1.9rem; padding: 0.3rem 0.55rem; white-space: nowrap; font-size: 0.73rem; }
  .quality-filter[aria-current="true"] { box-shadow: inset 0 -2px 0 var(--q-teal); background: color-mix(in srgb, var(--q-teal) 8%, var(--q-panel)); }
  .quality-workspace { flex: 1 0 auto; min-block-size: 0; }
  .quality-topbar { min-block-size: 2.65rem; padding-inline: 1rem; }
  .quality-scroll { overflow: visible; }
  .quality-page { inline-size: calc(100% - 2rem); padding-block: 1.3rem 2rem; }
  .quality-hero h2 { font-size: 1.5rem; }
  .quality-pipeline { grid-template-columns: minmax(0, 1fr); }
  .quality-pipeline li { border-inline-start: 0; padding-block: 0.35rem; }
  .quality-coverage-top { flex-direction: column; gap: 0.55rem; }
  .quality-coverage-stats { gap: 0.35rem; }
  .quality-form-section { padding: 1rem; }
  .quality-actions-wrap .quality-danger-button { order: 2; }
  .quality-table th, .quality-table td { padding-inline: 0.65rem; }
  .quality-object-title { max-inline-size: 10rem; }
  .quality-toast { position: fixed; inset-block-end: 1rem; padding-inline: 0.75rem; }
}
@media (prefers-reduced-motion: reduce) {
  .quality-workbench * { animation-duration: 0.01ms !important; transition-duration: 0.01ms !important; }
}
`;

let installed = false;

/** 幂等注入样式；不依赖 DOM 实现以便单测导入模块。 */
export function installQualityStyles(): void {
  if (installed || typeof document === "undefined") return;
  installed = true;
  if (document.querySelector("style[data-ghrah-quality]")) return;
  const style = document.createElement("style");
  style.dataset.ghrahQuality = "";
  style.textContent = qualityStyles;
  document.head.appendChild(style);
}
