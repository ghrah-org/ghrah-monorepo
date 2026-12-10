export const shellStyles = `
.core-ability-entry {
  inline-size: 100%;
  padding: var(--ghrah-ui-space-text-3, 0.375em) var(--ghrah-ui-space-text-6, 0.75em);
  border: var(--ghrah-ui-border-width, 1px) solid currentColor;
  border-radius: var(--ghrah-ui-radius-sm, 0.4rem);
  background: transparent;
  color: var(--ghrah-ui-color-text, inherit);
  font: var(--ghrah-ui-font-size-body, 0.875rem) / var(--ghrah-ui-line-height-body, 1.4)
    var(--ghrah-ui-font-family, system-ui, "PingFang SC", "Microsoft YaHei", sans-serif);
  text-align: start;
  white-space: nowrap;
  cursor: pointer;
}
.core-ability-entry:focus-visible { outline: 2px solid var(--ghrah-ui-color-focus, #6875d8); outline-offset: 2px; }

.core-ability-overlay {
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
  background: var(--ghrah-ui-color-canvas, light-dark(#fcfaf4, #101312));
  color: var(--ghrah-ui-color-text, light-dark(#1b1a17, #ecede8));
  color-scheme: var(--ghrah-ui-color-scheme, light dark);
  font: var(--ghrah-ui-font-size-body, 0.875rem) / var(--ghrah-ui-line-height-body, 1.4)
    var(--ghrah-ui-font-family, system-ui, "PingFang SC", "Microsoft YaHei", sans-serif);
}
.core-ability-overlay[open] { display: grid; grid-template-rows: auto minmax(0, 1fr); }
.core-ability-overlay .ability-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--ghrah-ui-space-4, 1rem);
  padding: 0.75rem clamp(1rem, 4vw, 3rem);
  background: var(--ghrah-ui-color-chrome, light-dark(#f0ede4, #0a0d0c));
  border-block-end: var(--ghrah-ui-border-width, 1px) solid var(--ghrah-ui-color-border, light-dark(#e2ded2, #2b302c));
}
.core-ability-overlay .ability-header h1 {
  font-size: var(--ghrah-ui-font-size-page-title, 1.25rem);
  line-height: var(--ghrah-ui-line-height-title, 1.25);
  margin: 0;
}
.core-ability-overlay .ability-header button { font: inherit; cursor: pointer; }
.core-ability-overlay .core-ability-page { overflow: auto; }
`;
