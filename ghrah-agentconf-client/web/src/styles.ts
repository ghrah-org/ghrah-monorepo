export const connectionsStyles = `
.connections {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  min-width: 0;
  min-height: 100%;
  color: inherit;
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
  background: var(--settings-card);
}
.connections-body {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 0.5rem;
  min-height: 0;
}
.connections-field, .connections fieldset { display: grid; gap: 0.5rem; }
.connections fieldset { margin: 0; padding: 0; min-width: 0; border: 0; }
.connections-body > .connections-note { margin: 0; }
.connections-note, .connections-field small, .connections-capabilities dt { color: var(--settings-muted); }
.connections-nav, .connections-toolbar { display: flex; flex-wrap: wrap; gap: 0.5rem; align-items: end; }
.connections button, .connections input, .connections select, .connections textarea {
  box-sizing: border-box;
  min-width: 0;
  border: 1px solid var(--settings-border);
  padding: 0.35rem 0.75rem;
  color: inherit;
  background: var(--settings-card);
  font: inherit;
}
.connections textarea { resize: vertical; font-family: monospace; }
.connections button { cursor: pointer; }
.connections button:disabled { opacity: 0.55; cursor: default; }
.connections-nav button, .connections-table button { background: transparent; }
.connections-nav button[aria-selected="true"], .connections-table tr[aria-selected="true"] {
  background: var(--settings-active);
}
.connections-toolbar .connections-field { min-width: min(12rem, 100%); }
.connections-workspace { display: grid; flex: 1; min-width: 0; min-height: 0; }
.connections-table-wrap { min-width: 0; min-height: 0; overflow: auto; }
.connections-table { width: 100%; border-collapse: collapse; }
.connections-table th, .connections-table td {
  padding: 0.35rem 0.5rem;
  border-bottom: 1px solid var(--settings-border);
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
  gap: 0.5rem;
  box-sizing: border-box;
  width: min(32rem, 100%);
  padding: 0.75rem;
  overflow: auto;
  border-left: 1px solid var(--settings-border);
  background: var(--settings-card);
  box-shadow: -0.3rem 0 1rem rgb(0 0 0 / 22%);
}
.connections-form-head {
  position: sticky;
  top: 0;
  z-index: 1;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 0.75rem;
  padding-bottom: 0.5rem;
  background: var(--settings-card);
}
.connections-form-head h2, .connections-capability-block h3 {
  margin: 0;
  overflow-wrap: anywhere;
  font: inherit;
  font-weight: 600;
}
.connections-check { display: flex; gap: 0.4rem; align-items: center; }
.connections-capability-block { display: grid; gap: 0.5rem; }
.connections-capabilities {
  display: grid;
  grid-template-columns: minmax(5rem, 9rem) minmax(0, 1fr);
  gap: 0.35rem 0.75rem;
  margin: 0;
}
.connections-capabilities dd { margin: 0; overflow-wrap: anywhere; }
.connections-capabilities pre { margin: 0; white-space: pre-wrap; }
.connections [role="alert"] { color: light-dark(#9a2020, #ffaeae); }
.connections [role="alertdialog"] { padding: 0.5rem; border: 1px solid var(--settings-border); }
.connections [role="alertdialog"] p { margin: 0 0 0.5rem; }
.connections [role="alertdialog"] button + button { margin-inline-start: 0.5rem; }
@container connections (max-width: 52rem) {
  .connections-body { flex: 0 1 auto; }
  .connections-table-wrap { max-height: 24rem; }
  .connections-drawer { position: static; justify-content: start; }
  .connections .connections-drawer-backdrop { display: none; }
  .connections-form { border-left: 0; border-top: 1px solid var(--settings-border); box-shadow: none; }
}
`;
