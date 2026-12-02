export const styles = `
.core-ability-entry {
  inline-size: 100%;
  padding: 0.3125rem 0.5rem;
  border: 1px solid currentColor;
  border-radius: 0.4rem;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: start;
  white-space: nowrap;
  cursor: pointer;
}
.core-ability-overlay {
  --ability-chrome: #f0ede4;
  --ability-bg: #fcfaf4;
  --ability-surface: #fff;
  --ability-border: #e2ded2;
  --ability-text: #1b1a17;
  --ability-muted: #56544e;
  --ability-selected: #ebe7db;
  --ability-danger: #b23a2e;
  --color-border: var(--ability-border);
  --color-border-strong: #b5afa1;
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
  --font-ui-body: 0.875rem;
  --font-ui-code: 0.75rem;
  --font-ui-eyebrow: 0.6875rem;
  --font-ui-note: 0.75rem;
  --leading-note: 1.45;
  --leading-tight: 1.2;
  --radius-lg: 0.75rem;
  --radius-md: 0.5rem;
  --spacing-2: 0.5rem;
  --spacing-3: 0.75rem;
  --spacing-4: 1rem;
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
  background: var(--ability-bg);
  color: var(--ability-text);
  color-scheme: light dark;
  font: 0.875rem/1.45 system-ui, sans-serif;
}
.core-ability-overlay::backdrop { background: var(--ability-bg); }
.core-ability-overlay .ability-frame { display: grid; grid-template-rows: auto minmax(0, 1fr); block-size: 100%; }
.core-ability-overlay .ability-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  padding: 0.75rem clamp(1rem, 4vw, 3rem);
  background: var(--ability-chrome);
  border-block-end: 1px solid var(--ability-border);
}
.core-ability-overlay h1 { font-size: 1.375rem; margin: 0; }
.core-ability-overlay :where(h2, p, ul) { margin: 0; overflow-wrap: anywhere; }
.core-ability-overlay .ability-workspace { overflow: auto; padding: clamp(0.75rem, 3vw, 2rem); }
.core-ability-overlay .ability-catalog { max-inline-size: 74rem; margin-inline: auto; }
.core-ability-overlay .ability-panel {
  display: grid;
  min-inline-size: 0;
  gap: 0.75rem;
  padding: 1rem;
  border: 1px solid var(--ability-border);
  border-radius: 0.75rem;
  background: var(--ability-surface);
}
.core-ability-overlay .ability-definition {
  margin: 0.5rem 0 0;
  max-block-size: 45dvh;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.core-ability-overlay .ability-meta { color: var(--ability-muted); }
.core-ability-overlay :where(button, select, input, textarea) {
  box-sizing: border-box;
  max-inline-size: 100%;
  padding: 0.4rem 0.65rem;
  border: 1px solid var(--ability-border);
  border-radius: 0.4rem;
  background: var(--ability-surface);
  color: inherit;
  font: inherit;
}
.core-ability-overlay button { cursor: pointer; }
.core-ability-overlay button[aria-pressed=true] { background: var(--ability-selected); box-shadow: inset 0.125rem 0 currentColor; }
.core-ability-overlay button:disabled { opacity: 0.55; cursor: default; }
.core-ability-overlay :where(form, label, .ability-access) { display: grid; gap: 0.5rem; }
.core-ability-overlay details form { margin-block-start: 0.5rem; }
.core-ability-overlay .ability-access li { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; }
.core-ability-overlay .ability-error { margin: 0 auto 0.75rem; max-inline-size: 74rem; color: var(--ability-danger); }
@media (prefers-color-scheme: dark) {
  .core-ability-overlay {
    --ability-chrome: #0a0d0c;
    --ability-bg: #101312;
    --ability-surface: #171a18;
    --ability-border: #2b302c;
    --ability-text: #ecede8;
    --ability-muted: #a9ada6;
    --ability-selected: #232824;
    --ability-danger: #e08a80;
    --color-border-strong: #454c47;
    --color-success: #83c49a;
    --color-warn: #d0ab76;
    --color-ac-converse: #a6aef5;
  }
}
`;
