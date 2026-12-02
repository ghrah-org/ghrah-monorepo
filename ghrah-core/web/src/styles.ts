export const styles = `
.core-ability-page {
  --ability-chrome: #f0ede4;
  --ability-bg: #fcfaf4;
  --ability-surface: #fff;
  --ability-border: #e2ded2;
  --ability-text: #1b1a17;
  --ability-muted: #56544e;
  --ability-selected: #ebe7db;
  --ability-danger: #b23a2e;
  --color-bg: var(--ability-bg);
  --color-selected-line: var(--color-ac-converse);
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
  color: var(--ability-text);
  color-scheme: light dark;
  font: 0.875rem/1.45 system-ui, sans-serif;
}
.core-ability-page :where(h2, p, ul) { margin: 0; overflow-wrap: anywhere; }
.core-ability-page .ability-workspace { padding: clamp(0.75rem, 3vw, 2rem); }
.core-ability-page .ability-import-notice { max-inline-size: 74rem; margin: 0 auto 0.75rem; color: var(--color-success); }
.core-ability-page .ability-catalog { max-inline-size: 74rem; margin-inline: auto; }
.core-ability-page .ability-panel {
  display: grid;
  min-inline-size: 0;
  gap: 0.75rem;
  padding: 1rem;
  border: 1px solid var(--ability-border);
  border-radius: 0.75rem;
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
  padding: 0.4rem 0.65rem;
  border: 1px solid var(--ability-border);
  border-radius: 0.4rem;
  background: var(--ability-surface);
  color: inherit;
  font: inherit;
}
.core-ability-page button { cursor: pointer; }
.core-ability-page button[aria-pressed=true] { background: var(--ability-selected); box-shadow: inset 0.125rem 0 currentColor; }
.core-ability-page button:disabled { opacity: 0.55; cursor: default; }
.core-ability-page :where(form, label, .ability-access) { display: grid; gap: 0.5rem; }
.core-ability-page details form { margin-block-start: 0.5rem; }
.core-ability-page .ability-access li { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; }
.core-ability-page .ability-error { margin: 0 auto 0.75rem; max-inline-size: 74rem; color: var(--ability-danger); }
@media (prefers-color-scheme: dark) {
  .core-ability-page {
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
