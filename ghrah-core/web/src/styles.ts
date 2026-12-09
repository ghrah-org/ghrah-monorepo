export const styles = `
.core-ability-page {
  --ability-bg: var(--ghrah-ui-color-canvas, light-dark(#fcfaf4, #101312));
  --ability-surface: var(--ghrah-ui-color-surface, light-dark(#fff, #171a18));
  --ability-border: var(--ghrah-ui-color-border, light-dark(#e2ded2, #2b302c));
  --ability-text: var(--ghrah-ui-color-text, light-dark(#1b1a17, #ecede8));
  --ability-muted: var(--ghrah-ui-color-text-muted, light-dark(#56544e, #a9ada6));
  --ability-selected: var(--ghrah-ui-color-selected, light-dark(#ebe7db, #232824));
  --ability-danger: var(--ghrah-ui-color-danger, light-dark(#b23a2e, #e08a80));
  --color-bg: var(--ability-bg);
  --color-selected-line: var(--color-ac-converse);
  --color-border: var(--ability-border);
  --color-border-strong: var(--ghrah-ui-color-border-strong, light-dark(#b5afa1, #454c47));
  --color-danger: var(--ability-danger);
  --color-success: #367345;
  --color-surface: var(--ability-surface);
  --color-surface-2: var(--ability-bg);
  --color-surface-3: var(--ability-selected);
  --color-text: var(--ability-text);
  --color-text-muted: var(--ability-muted);
  --color-text-subtle: var(--ability-muted);
  --color-warn: #845417;
  --color-ac-converse: #565d9b;
  --font-ui-body: var(--ghrah-ui-font-size-body, 0.875rem);
  --font-ui-code: var(--ghrah-ui-font-size-caption, 0.75rem);
  --font-ui-eyebrow: var(--ghrah-ui-font-size-caption, 0.75rem);
  --font-ui-note: var(--ghrah-ui-font-size-secondary, 0.8125rem);
  --leading-note: var(--ghrah-ui-line-height-body, 1.4);
  --leading-tight: var(--ghrah-ui-line-height-title, 1.25);
  --radius-lg: var(--ghrah-ui-radius-lg, 0.75rem);
  --radius-md: var(--ghrah-ui-radius-md, 0.5rem);
  --spacing-2: var(--ghrah-ui-space-2, 0.5rem);
  --spacing-3: var(--ghrah-ui-space-3, 0.75rem);
  --spacing-4: var(--ghrah-ui-space-4, 1rem);
  color: var(--ability-text);
  color-scheme: light dark;
  font: var(--ghrah-ui-font-size-body, 0.875rem) / var(--ghrah-ui-line-height-body, 1.4)
    var(--ghrah-ui-font-family, system-ui, "PingFang SC", "Microsoft YaHei", sans-serif);
}
.core-ability-page :where(h2, p, ul) { margin: 0; overflow-wrap: anywhere; }
.core-ability-page .ability-workspace { padding: clamp(0.75rem, 3vw, 2rem); }
.core-ability-page .ability-import-notice { max-inline-size: 74rem; margin: 0 auto 0.75rem; color: var(--color-success); }
.core-ability-page .ability-catalog { max-inline-size: 74rem; margin-inline: auto; }
.core-ability-page .ability-panel {
  display: grid;
  min-inline-size: 0;
  gap: var(--ghrah-ui-space-3, 0.75rem);
  padding: var(--ghrah-ui-space-4, 1rem);
  border: var(--ghrah-ui-border-width, 1px) solid var(--ability-border);
  border-radius: var(--radius-lg);
  background: var(--ability-surface);
}
.core-ability-page .ability-definition {
  margin: 0.5rem 0 0;
  max-block-size: 45dvh;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.core-ability-page .ability-meta { color: var(--ability-muted); }
.core-ability-page :where(button, select, input, textarea) {
  box-sizing: border-box;
  max-inline-size: 100%;
  padding: var(--ghrah-ui-space-text-3, var(--ghrah-ui-space-control-block, 0.375rem))
    var(--ghrah-ui-space-text-6, var(--ghrah-ui-space-control-inline, 0.625rem));
  border: var(--ghrah-ui-border-width, 1px) solid var(--ability-border);
  border-radius: 0.4rem;
  background: var(--ability-surface);
  color: inherit;
  font: inherit;
}
.core-ability-page button { cursor: pointer; }
.core-ability-page code { font-family: var(--ghrah-ui-font-family-mono, monospace); }
.core-ability-page :focus-visible { outline: 2px solid var(--ghrah-ui-color-focus, #6875d8); outline-offset: 2px; }
.core-ability-page button[aria-pressed=true] { background: var(--ability-selected); box-shadow: inset 0.125rem 0 currentColor; }
.core-ability-page button:disabled { opacity: 0.55; cursor: default; }
.core-ability-page :where(form, label, .ability-access) { display: grid; gap: var(--ghrah-ui-space-text-4, 0.5em); }
.core-ability-page details form { margin-block-start: var(--ghrah-ui-space-2, 0.5rem); }
.core-ability-page .ability-access li { display: flex; align-items: center; justify-content: space-between; gap: var(--ghrah-ui-space-2, 0.5rem); }
.core-ability-page .ability-error { margin: 0 auto 0.75rem; max-inline-size: 74rem; color: var(--ability-danger); }
@media (prefers-color-scheme: dark) {
  .core-ability-page {
    --color-success: #83c49a;
    --color-warn: #d0ab76;
    --color-ac-converse: #a6aef5;
  }
}
`;
