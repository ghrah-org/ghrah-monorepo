export const roomWorkspaceStyles = `
.subject-project .project-navigation {
  display: flex;
  padding: 0;
  overflow: hidden;
}
.subject-project .subject-navigation-contents { flex: 1; min-inline-size: 0; min-block-size: 0; }
.subject-project .room-navigation {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-inline-size: 0;
  min-block-size: 0;
}
.subject-project:has(.room-navigation--collapsed) { --project-nav-width: 2.25rem; }
.subject-project .room-sidebar-head {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  min-block-size: 2.25rem;
  padding-inline: 0.375rem;
}
.subject-project .room-navigation--collapsed .room-sidebar-head { justify-content: center; }
.subject-project .room-sidebar-panel {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-block-size: 0;
  overflow: hidden;
}
.subject-project .room-sidebar-panel[hidden] { display: none; }
.subject-project .room-sidebar-scroll {
  flex: 1;
  min-block-size: 0;
  padding: 0 0.625rem 0.625rem;
  overflow: hidden auto;
  scrollbar-width: thin;
}
.subject-project .room-sidebar-panel nav {
  flex: none;
  padding: 0.625rem;
  border-block-start: var(--project-border-width) solid var(--project-border);
}
.subject-project .room-sidebar-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--project-space-1);
  margin-block-end: 0.4375rem;
}
.subject-project .room-sidebar-heading h2 { margin: 0; font-size: var(--project-font-size-body); }
.subject-project .room-sidebar-empty { color: var(--project-muted); margin: var(--project-space-2); }
.subject-project :where(.room-sidebar-head, .room-sidebar-scroll, .workspace-tabs-scroll) button {
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.subject-project :where(.room-sidebar-scroll, .room-sidebar-head, .workspace-tabs-scroll) button:disabled {
  cursor: default;
  opacity: 0.55;
}
.subject-project :where(.room-sidebar-scroll, .room-sidebar-head) button:focus-visible,
.subject-project .workspace-tabs-scroll button:focus-visible {
  outline: 2px solid var(--project-focus);
  outline-offset: -2px;
}
.subject-project .room-sidebar-toggle { inline-size: 1.75rem; block-size: 1.75rem; border-radius: 0.375rem; }
.subject-project .room-sidebar-toggle:hover { background: var(--project-hover); }
.subject-project .room-sidebar-heading .room-sidebar-create,
.subject-project .room-sidebar-create-form button[type=submit] {
  padding: var(--ghrah-ui-space-text-2, 0.25em) var(--ghrah-ui-space-text-5, 0.625em);
  border-radius: 0.375rem;
  background: var(--project-highlight);
  color: var(--project-on-highlight);
  font-size: var(--project-font-size-caption);
  white-space: nowrap;
}
.subject-project .room-sidebar-create-form {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto auto;
  gap: var(--project-space-1);
  margin-block-end: var(--project-space-2);
}
.subject-project .room-sidebar-create-form input {
  min-inline-size: 0;
  padding: var(--ghrah-ui-space-text-3, 0.375em);
  border: var(--project-border-width) solid var(--project-border-strong);
  border-radius: 0.375rem;
  background: var(--project-surface);
  color: inherit;
  font: inherit;
}
.subject-project .room-sidebar-list { display: grid; gap: 0.1875rem; }
.subject-project .room-list-item { position: relative; min-inline-size: 0; }
.subject-project .room-sidebar-scroll .room-list-row {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: var(--ghrah-ui-space-text-2, 0.25em) var(--ghrah-ui-space-text-3, 0.375em);
  inline-size: 100%;
  min-block-size: 2rem;
  padding-block: var(--ghrah-ui-space-text-3, 0.375em);
  padding-inline: var(--ghrah-ui-space-text-5, 0.625em) 2rem;
  border-radius: 0.625rem;
  text-align: start;
}
.subject-project .room-list-row:hover,
.subject-project .room-row-actions > button:hover,
.subject-project .room-row-menu button:hover { background: var(--project-hover); }
.subject-project .room-list-row[aria-current=page] {
  background: var(--project-selected);
  box-shadow: inset 0.125rem 0 var(--project-highlight);
  font-weight: 700;
}
.subject-project .room-list-title, .subject-project .workspace-tab-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.subject-project .room-list-icon, .subject-project .workspace-tab-mark { color: #6875d8; font-weight: 800; }
.subject-project .room-member-count { color: var(--project-muted); font-size: var(--project-font-size-caption); }
.subject-project .room-member-stack { display: flex; grid-column: 2 / 4; gap: 0.1875rem; }
.subject-project .room-member-stack span {
  display: grid;
  inline-size: 1.25rem;
  block-size: 1.25rem;
  place-items: center;
  border-radius: 50%;
  background: var(--project-hover);
  font-size: 0.6875rem;
}
.subject-project .room-row-actions { position: absolute; inset-block-start: 0.125rem; inset-inline-end: 0.125rem; }
.subject-project .room-row-actions > button { inline-size: 1.625rem; block-size: 1.625rem; border-radius: 0.375rem; }
.subject-project .room-row-menu {
  position: absolute;
  inset-inline-end: 0;
  z-index: 1;
  display: grid;
  min-inline-size: max-content;
  padding: var(--project-space-1);
  border: var(--project-border-width) solid var(--project-border);
  border-radius: var(--project-radius-md);
  background: var(--project-surface);
  box-shadow: 0 0.375rem 1rem rgb(0 0 0 / 12%);
}
.subject-project .room-row-menu button {
  padding: var(--ghrah-ui-space-text-3, var(--project-control-padding-block))
    var(--ghrah-ui-space-text-6, var(--project-control-padding-inline));
  text-align: start;
}
.subject-project .room-sidebar-scroll .project-error { color: var(--project-danger); overflow-wrap: anywhere; }
.subject-project .project-workspace-bar:has(.workspace-tabs-scroll) { padding: 0; min-inline-size: 0; }
.subject-project .workspace-tabs-scroll {
  display: flex;
  flex: 1;
  align-self: stretch;
  min-inline-size: 0;
  overflow: auto hidden;
  scrollbar-width: thin;
}
.subject-project .workspace-tab {
  position: relative;
  display: flex;
  flex: 0 0 8.75rem;
  align-items: center;
  min-inline-size: 0;
  border-inline-end: var(--project-border-width) solid var(--project-border);
  background: var(--project-chrome);
  color: var(--project-muted);
}
.subject-project .workspace-tab--active { background: var(--project-selected); color: var(--project-text); }
.subject-project .workspace-tab--active::after {
  position: absolute;
  inset: auto 0.625rem 0;
  block-size: 0.125rem;
  border-radius: 0.125rem 0.125rem 0 0;
  background: var(--project-highlight);
  content: "";
}
.subject-project .workspace-tab [role=tab] {
  display: flex;
  flex: 1;
  align-items: center;
  align-self: stretch;
  min-inline-size: 0;
  padding-inline: var(--ghrah-ui-space-text-6, 0.75em) var(--ghrah-ui-space-text-2, 0.25em);
  gap: var(--ghrah-ui-space-text-4, 0.5em);
  text-align: start;
}
.subject-project .workspace-tab-close { flex: none; padding: var(--project-space-1) var(--project-space-2); }
.subject-project .workspace-tab-close:hover { background: var(--project-hover); }
.subject-project .room-editor { display: grid; justify-items: start; gap: var(--project-space-2); min-inline-size: 0; }
.subject-project .room-details-drawer {
  position: fixed;
  inset: 0 0 0 auto;
  box-sizing: border-box;
  inline-size: min(27rem, 100%);
  block-size: 100dvh;
  max-inline-size: 100%;
  max-block-size: 100dvh;
  margin: 0;
  padding: 0;
  border: 0;
  border-inline-start: var(--project-border-width) solid var(--project-border);
  background: var(--project-canvas);
  color: var(--project-text);
  box-shadow: -0.5rem 0 2rem rgb(0 0 0 / 20%);
}
.subject-project .room-details-drawer::backdrop { background: var(--project-dialog-overlay); }
.subject-project .room-details-shell {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
  block-size: 100%;
}
.subject-project .room-details-head {
  display: flex;
  align-items: start;
  justify-content: space-between;
  gap: var(--project-space-3);
  padding: 0.875rem;
  border-block-end: var(--project-border-width) solid var(--project-border);
  background: var(--project-surface);
}
.subject-project .room-details-head :where(h2,p) { margin: 0; overflow-wrap: anywhere; }
.subject-project .room-details-head h2 { font-size: var(--ghrah-ui-font-size-section-title, 1rem); }
.subject-project .room-details-head p { color: var(--project-muted); }
.subject-project .room-details-body { overflow: auto; padding: 0.875rem; }
.subject-project .room-history-actions {
  display: grid;
  justify-items: start;
  gap: var(--project-space-2);
  margin-block-end: 0.875rem;
  padding-block-end: 0.875rem;
  border-block-end: var(--project-border-width) solid var(--project-border);
}
.subject-project .room-history-actions p { margin: 0; color: var(--project-muted); }
.subject-project .room-history-actions [role="alert"] { color: var(--project-danger); }
.subject-project .room-details-body .room-editor { gap: 0.875rem; }
.subject-project .room-details-body .project-error { color: var(--project-danger); }
.subject-project .room-details-body form { display: grid; justify-items: start; gap: 0.375rem; }
.subject-project .room-details-body label { display: grid; gap: 0.3125rem; }
.subject-project .room-details-drawer :where(input,select,button) {
  max-inline-size: 100%;
  border: var(--project-border-width) solid var(--project-border-strong);
  border-radius: 0.375rem;
  padding: var(--ghrah-ui-space-text-3, var(--project-control-padding-block))
    var(--ghrah-ui-space-text-6, var(--project-control-padding-inline));
  color: inherit;
  background: var(--project-surface);
  font: inherit;
}
.subject-project .room-details-drawer button:disabled { opacity: 0.55; }
@container observer-view (width <= 48rem) {
  .subject-project .subject-navigation-contents { align-items: stretch; }
  .subject-project .room-navigation { flex-direction: row-reverse; }
  .subject-project .room-sidebar-panel { min-inline-size: 0; }
  .subject-project .room-sidebar-head { padding: 0; }
  .subject-project .room-sidebar-toggle { inline-size: 2.25rem; block-size: 2.25rem; }
  .subject-project .room-sidebar-scroll {
    display: flex;
    align-items: center;
    gap: var(--project-space-2);
    padding: 0.25rem;
    overflow: auto;
  }
  .subject-project .room-sidebar-heading { flex: none; margin: 0; }
  .subject-project .room-sidebar-heading h2, .subject-project .room-member-stack { display: none; }
  .subject-project .room-sidebar-heading .room-sidebar-create { min-block-size: 2.25rem; }
  .subject-project .room-sidebar-create-form { flex: 0 0 100%; margin: 0; }
  .subject-project .room-sidebar-empty { white-space: nowrap; margin: 0; }
  .subject-project .room-sidebar-list { flex: none; }
  .subject-project .room-list-item { max-inline-size: 12rem; }
  .subject-project .room-sidebar-scroll .room-list-row { min-block-size: 2.25rem; }
  /* 菜单在当前条目下方展开，避免被横向滚动区域裁掉。 */
  .subject-project .room-sidebar-scroll:has(.room-row-menu) { align-items: start; }
  .subject-project .room-row-actions { position: static; }
  .subject-project .room-row-actions > button {
    position: absolute;
    inset-block-start: 0.125rem;
    inset-inline-end: 0.125rem;
    inline-size: 2rem;
    block-size: 2rem;
  }
  .subject-project .room-row-menu { position: static; display: flex; }
  .subject-project .room-sidebar-panel nav { padding: 0.125rem 0.25rem; overflow-x: auto; }
  .subject-project .room-sidebar-panel nav ul { display: flex; }
  .subject-project .workspace-tab { flex-basis: 7.25rem; }
}
`;
