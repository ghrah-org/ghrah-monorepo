export const connectionsStyles = `
.connections {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: var(--ghrah-ui-space-2, 0.5rem);
  min-width: 0;
  min-height: 100%;
  --connections-surface: var(--ghrah-ui-color-surface, light-dark(#fff, #1d211f));
  --connections-field: var(--ghrah-ui-color-field, var(--connections-surface));
  --connections-border: var(--ghrah-ui-color-border, light-dark(#dfe3ea, #343943));
  --connections-muted: var(--ghrah-ui-color-text-muted, light-dark(#626c7e, #a4aab6));
  color-scheme: var(--ghrah-ui-color-scheme, light dark);
  color: var(--ghrah-ui-color-text, light-dark(#272b38, #eef0f5));
  font: var(--ghrah-ui-font-size-body, 0.875rem) / var(--ghrah-ui-line-height-body, 1.4)
    var(--ghrah-ui-font-family, system-ui, "PingFang SC", "Microsoft YaHei", sans-serif);
  container: connections / inline-size;
}
.connections > .connections-note { margin: 0; }
.connections-view {
  position: relative;
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
}
.connections-switch-confirm {
  position: absolute;
  z-index: 6;
  top: 3rem;
  align-self: center;
  background: var(--connections-surface);
}
.connections-body {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--ghrah-ui-space-2, 0.5rem);
  min-height: 0;
}
.connections-field, .connections fieldset { display: grid; gap: var(--ghrah-ui-space-text-4, 0.5em); }
.connections fieldset { margin: 0; padding: 0; min-width: 0; border: 0; }
.connections-body > .connections-note { margin: 0; }
.connections-note, .connections-field small, .connections-capabilities dt { color: var(--connections-muted); }
.connections-nav, .connections-toolbar { display: flex; flex-wrap: wrap; gap: var(--ghrah-ui-space-text-4, 0.5em); align-items: end; }
.connections button, .connections input, .connections select, .connections textarea {
  box-sizing: border-box;
  min-width: 0;
  border: var(--ghrah-ui-border-width, 1px) solid var(--connections-border);
  border-radius: var(--ghrah-ui-radius-sm, 0.25rem);
  padding: var(--ghrah-ui-space-text-3, var(--ghrah-ui-space-control-block, 0.375rem))
    var(--ghrah-ui-space-text-6, var(--ghrah-ui-space-control-inline, 0.625rem));
  color: inherit;
  background: var(--connections-field);
  font: inherit;
}
.connections textarea { resize: vertical; font-family: var(--ghrah-ui-font-family-mono, monospace); }
.connections button { cursor: pointer; }
.connections :focus-visible { outline: 2px solid var(--ghrah-ui-color-focus, #6875d8); outline-offset: 2px; }
.connections button:disabled { opacity: 0.55; cursor: default; }
.connections-nav button, .connections-table button { background: transparent; }
.connections-nav button[aria-selected="true"], .connections-table tr[aria-selected="true"] {
  background: var(--ghrah-ui-color-selected, light-dark(#e2e8f3, #303541));
}
.connections-toolbar .connections-field { min-width: min(12rem, 100%); }
.connections-workspace { display: grid; flex: 1; min-width: 0; min-height: 0; }
.connections-table-wrap { min-width: 0; min-height: 0; overflow: auto; }
.connections-table { width: 100%; border-collapse: collapse; }
.connections-table th, .connections-table td {
  padding: var(--ghrah-ui-space-text-3, 0.375em) var(--ghrah-ui-space-text-4, 0.5em);
  border-bottom: var(--ghrah-ui-border-width, 1px) solid var(--connections-border);
  text-align: start;
  overflow-wrap: anywhere;
}
.connections-table button { border: 0; padding: 0; text-align: start; }
.connections-table tbody tr { cursor: pointer; }
.connections-table button:hover { text-decoration: underline; }
.connections-drawer {
  position: absolute;
  inset: 0;
  z-index: 5;
  display: flex;
  justify-content: flex-end;
}
.connections .connections-drawer-backdrop {
  position: absolute;
  inset: 0;
  border: 0;
  padding: 0;
  background: rgb(0 0 0 / 42%);
}
.connections-form {
  position: relative;
  display: grid;
  align-content: start;
  gap: var(--ghrah-ui-space-2, 0.5rem);
  box-sizing: border-box;
  width: min(32rem, 100%);
  padding: var(--ghrah-ui-space-3, 0.75rem);
  overflow: auto;
  border-left: var(--ghrah-ui-border-width, 1px) solid var(--connections-border);
  background: var(--connections-surface);
  box-shadow: -0.3rem 0 1rem rgb(0 0 0 / 22%);
}
.connections-form-head {
  position: sticky;
  top: 0;
  z-index: 1;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--ghrah-ui-space-3, 0.75rem);
  padding-bottom: var(--ghrah-ui-space-2, 0.5rem);
  background: var(--connections-surface);
}
.connections-form-head h2, .connections-capability-block h3 {
  margin: 0;
  overflow-wrap: anywhere;
  font: inherit;
  font-size: var(--ghrah-ui-font-size-section-title, 1rem);
  font-weight: 600;
}
.connections-check { display: flex; gap: var(--ghrah-ui-space-text-4, 0.5em); align-items: center; }
.connections-capability-block { display: grid; gap: var(--ghrah-ui-space-2, 0.5rem); }
.connections-capabilities {
  display: grid;
  grid-template-columns: minmax(5rem, 9rem) minmax(0, 1fr);
  gap: 0.35rem var(--ghrah-ui-space-3, 0.75rem);
  margin: 0;
}
.connections-capabilities dd { margin: 0; overflow-wrap: anywhere; }
.connections-capabilities pre { margin: 0; white-space: pre-wrap; }
.connections [role="alert"] { color: var(--ghrah-ui-color-danger, light-dark(#9a2020, #ffaeae)); }
.connections [role="alertdialog"] { padding: var(--ghrah-ui-space-2, 0.5rem); border: var(--ghrah-ui-border-width, 1px) solid var(--connections-border); }
.connections [role="alertdialog"] p { margin: 0 0 0.5rem; }
.connections [role="alertdialog"] button + button { margin-inline-start: var(--ghrah-ui-space-2, 0.5rem); }
@container connections (max-width: 52rem) {
  .connections-body { flex: 0 1 auto; }
  .connections-table-wrap { max-height: 24rem; }
  .connections-drawer { position: static; justify-content: start; }
  .connections .connections-drawer-backdrop { display: none; }
  .connections-form { border-left: 0; border-top: var(--ghrah-ui-border-width, 1px) solid var(--connections-border); box-shadow: none; }
}
`;
