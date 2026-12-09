export const settingsStyles = `
.instance-settings-dialog {
  --settings-bg: var(--ghrah-ui-color-canvas, light-dark(#f4f6f9, #181d22));
  --settings-sidebar: var(--ghrah-ui-color-chrome, light-dark(#eef0f4, #1c2129));
  --settings-toolbar: var(--ghrah-ui-color-surface, light-dark(#fff, #21262e));
  --settings-border: var(--ghrah-ui-color-border, light-dark(#dfe3ea, #343943));
  --settings-text: var(--ghrah-ui-color-text, light-dark(#272b38, #eef0f5));
  --settings-muted: var(--ghrah-ui-color-text-muted, light-dark(#626c7e, #a4aab6));
  --settings-active: var(--ghrah-ui-color-selected, light-dark(#e2e8f3, #1d211f));
  --settings-mark: var(--ghrah-ui-color-field, light-dark(#dce1ea, #303541));
  --settings-card: var(--ghrah-ui-color-surface, light-dark(#fff, #1d211f));
  --settings-focus: var(--ghrah-ui-color-focus, light-dark(#3d718a, #86b8c5));
  position: fixed;
  inset: 0;
  inline-size: 100vw;
  block-size: 100dvh;
  max-inline-size: none;
  max-block-size: none;
  box-sizing: border-box;
  margin: 0;
  padding: 0;
  border: 0;
  overflow: hidden;
  background: var(--settings-bg);
  color: var(--settings-text);
  color-scheme: var(--ghrah-ui-color-scheme, light dark);
  font: var(--ghrah-ui-font-size-body, 0.875rem) / var(--ghrah-ui-line-height-body, 1.4)
    var(--ghrah-ui-font-family, system-ui, "PingFang SC", "Microsoft YaHei", sans-serif);
}
.instance-settings-layout { display: grid; grid-template-columns: clamp(13rem, 20.3vw, 20.625rem) minmax(0, 1fr); block-size: 100%; }
.instance-settings-sidebar { min-block-size: 0; overflow: auto; background: var(--settings-sidebar); border-inline-end: var(--ghrah-ui-border-width, 1px) solid var(--settings-border); }
.instance-settings-heading { display: flex; align-items: center; gap: var(--ghrah-ui-space-3, 0.75rem); min-block-size: 5.5rem; box-sizing: border-box; padding: var(--ghrah-ui-space-3, 0.75rem) var(--ghrah-ui-space-4, 1rem); border-block-end: var(--ghrah-ui-border-width, 1px) solid var(--settings-border); }
.instance-settings-heading div { display: grid; gap: var(--ghrah-ui-space-text-1, 0.125em); }
.instance-settings-heading div span, .instance-settings-toolbar div > span { color: var(--settings-muted); letter-spacing: 0.08em; font-size: var(--ghrah-ui-font-size-secondary, 0.8125rem); }
.instance-settings-brand { display: grid; place-items: center; inline-size: 2.625rem; block-size: 2.625rem; flex: 0 0 auto; border-radius: 0.875rem; background: #272b40; color: #fff; font-weight: 800; }
.instance-settings-nav { display: grid; gap: var(--ghrah-ui-space-text-3, 0.375em); padding: 0.875rem; }
.instance-settings-nav button {
  display: flex;
  align-items: center;
  gap: var(--ghrah-ui-space-text-6, 0.75em);
  min-block-size: 4rem;
  padding: var(--ghrah-ui-space-text-3, 0.375em) var(--ghrah-ui-space-text-6, 0.75em);
  border: var(--ghrah-ui-border-width, 1px) solid transparent;
  border-radius: 0.625rem;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: var(--ghrah-ui-font-size-body, 0.875rem);
  text-align: start;
  cursor: pointer;
}
.instance-settings-nav button span { display: grid; place-items: center; flex: 0 0 2rem; block-size: 2rem; border-radius: var(--ghrah-ui-radius-md, 0.5rem); background: var(--settings-mark); color: var(--settings-muted); font-weight: 800; }
.instance-settings-nav button[aria-current="page"] { border-color: var(--settings-focus); background: var(--settings-active); font-weight: 700; }
.instance-settings-nav button[aria-current="page"] span { background: var(--ghrah-ui-color-accent, #383f67); color: var(--ghrah-ui-color-on-accent, #d9dcff); }
.instance-settings-nav button:enabled:hover { background: var(--settings-active); }
.instance-settings-nav button:disabled { opacity: 0.55; cursor: default; }
.instance-settings-main { display: grid; min-inline-size: 0; min-block-size: 0; grid-template-rows: auto minmax(0, 1fr); }
.instance-settings-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 0.625rem; min-block-size: 5.5rem; box-sizing: border-box; padding: 0.75rem clamp(0.75rem, 2.25vw, 2.25rem); background: var(--settings-toolbar); border-block-end: var(--ghrah-ui-border-width, 1px) solid var(--settings-border); }
.instance-settings-toolbar h1 { margin: 0.125rem 0 0; font-size: var(--ghrah-ui-font-size-page-title, 1.25rem); line-height: var(--ghrah-ui-line-height-title, 1.25); }
.instance-settings-toolbar button { display: grid; place-items: center; align-content: center; inline-size: 2.75rem; block-size: 2.75rem; flex: 0 0 auto; padding: 0; border: var(--ghrah-ui-border-width, 1px) solid var(--settings-border); border-radius: 50%; background: var(--settings-card); color: inherit; font: inherit; line-height: 1; cursor: pointer; }
.instance-settings-toolbar button span { font-size: 1.25rem; }
.instance-settings-toolbar button small { font-size: var(--ghrah-ui-font-size-caption, 0.75rem); color: var(--settings-muted); }
.instance-settings-content { min-inline-size: 0; overflow: auto; padding: clamp(0.75rem, 2.25vw, 2.25rem); }
.instance-settings-content.is-ability { padding: 0; }
.instance-storage { display: grid; gap: var(--ghrah-ui-space-3, 0.75rem); max-inline-size: 65rem; }
.instance-storage :where(h2, h3, p, ul) { margin: 0; }
.instance-storage h2 { font-size: var(--ghrah-ui-font-size-section-title, 1rem); }
.instance-storage h3 { font-size: var(--ghrah-ui-font-size-body, 0.875rem); }
.instance-storage code { font-family: var(--ghrah-ui-font-family-mono, monospace); overflow-wrap: anywhere; }
.instance-storage-group { display: grid; gap: var(--ghrah-ui-space-2, 0.5rem); margin-block-start: var(--ghrah-ui-space-2, 0.5rem); }
.instance-storage-list, .instance-storage-sources { list-style: none; padding: 0; }
.instance-storage-list > li {
  display: grid; gap: var(--ghrah-ui-space-1, 0.25rem); padding: 0.625rem 0;
  border-block-end: var(--ghrah-ui-border-width, 1px) solid var(--settings-border);
}
.instance-storage-owner { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0.3rem var(--ghrah-ui-space-3, 0.75rem); }
.instance-storage-sources, .instance-storage-owner span { font-size: var(--ghrah-ui-font-size-secondary, 0.8125rem); overflow-wrap: anywhere; }

.instance-settings-dialog :focus-visible { outline: 2px solid var(--settings-focus); outline-offset: 2px; }
.instance-settings-scrim { position: fixed; inset: 0; z-index: 90; display: grid; place-items: center; padding: var(--ghrah-ui-space-4, 1rem); background: var(--ghrah-ui-color-dialog-overlay, rgb(0 0 0 / 54%)); }
.instance-settings-scrim section { box-sizing: border-box; inline-size: min(24rem, 100%); padding: 1.25rem; border: var(--ghrah-ui-border-width, 1px) solid var(--settings-border); border-radius: var(--ghrah-ui-radius-lg, 0.75rem); background: var(--settings-card); }
.instance-settings-scrim h2 { margin: 0; font-size: var(--ghrah-ui-font-size-section-title, 1rem); }
.instance-settings-scrim section div { display: flex; justify-content: flex-end; gap: var(--ghrah-ui-space-2, 0.5rem); }
.instance-settings-scrim button {
  padding: var(--ghrah-ui-space-text-3, 0.375em) var(--ghrah-ui-space-text-6, 0.75em);
  border: var(--ghrah-ui-border-width, 1px) solid var(--settings-border);
  border-radius: 0.4rem;
  background: var(--settings-active);
  color: inherit;
  font: inherit;
  cursor: pointer;
}
@media (width <= 44rem) {
  .instance-settings-layout { grid-template-columns: minmax(6.75rem, 29%) minmax(0, 1fr); }
  .instance-settings-heading { padding-inline: var(--ghrah-ui-space-2, 0.5rem); gap: 0.375rem; }
  .instance-settings-brand { inline-size: 1.75rem; block-size: 1.75rem; border-radius: var(--ghrah-ui-radius-md, 0.5rem); }
  .instance-settings-nav { padding: 0.375rem; }
  .instance-settings-nav button {
    padding-inline: var(--ghrah-ui-space-text-3, 0.375em);
    gap: var(--ghrah-ui-space-text-3, 0.375em);
    min-block-size: 3rem;
    font-size: var(--ghrah-ui-font-size-secondary, 0.8125rem);
  }
  .instance-settings-nav button span { flex-basis: 1rem; block-size: 1rem; }
}
`;
