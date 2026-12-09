// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
// SPDX-License-Identifier: Apache-2.0

const darkSurface = `
  --agent-a1: #8fb79c;
  --agent-a2: #d2a879;
  --agent-a3: #d98a7f;
  --agent-a4: #d6c07a;
  --agent-a5: #94a8b8;
  --agent-a6: #c99aa8;
  --agent-a7: #a6b894;
  --agent-a8: #b6a6c9;
  --row-tint-expanded: color-mix(in srgb, var(--color-surface-2) 36%, transparent);
  --row-tint-hover: color-mix(in srgb, var(--color-surface-2) 60%, transparent);
  --color-text-subtle: #7e827c;
  --color-success: #57b98d;
  --color-warn: #d6a94f;
  --room-dialog-message: #b0b7c3;
  color-scheme: dark;
`;

export const surfaceStyles = `
.room-card-surface {
  --agent-a1: #2e7d62;
  --agent-a2: #a55b2c;
  --agent-a3: #b03a2a;
  --agent-a4: #886d21;
  --agent-a5: #3f6c86;
  --agent-a6: #a3425a;
  --agent-a7: #5a6b4e;
  --agent-a8: #7c5a8f;
  --row-tint-expanded: color-mix(in srgb, var(--color-surface-2) 55%, transparent);
  --row-tint-hover: color-mix(in srgb, var(--color-surface-2) 70%, transparent);
  --chain-think: var(--agent-a5);
  --chain-read: var(--agent-a1);
  --chain-write: var(--agent-a4);
  --chain-converse: var(--agent-a2);
  --chain-tool: var(--agent-a6);
  --chain-spawn: var(--agent-a8);
  --chain-compact: var(--agent-a7);
  --chain-error: var(--color-danger);
  --chain-unknown: var(--color-text-subtle);
  --spacing-2: var(--ghrah-ui-space-2, 0.5rem);
  --spacing-3: var(--ghrah-ui-space-3, 0.75rem);
  --spacing-4: var(--ghrah-ui-space-4, 1rem);
  --radius-md: var(--ghrah-ui-radius-md, 0.375rem);
  --radius-lg: var(--ghrah-ui-radius-lg, 0.5rem);
  --font-ui-note: var(--ghrah-ui-font-size-secondary, 0.8125rem);
  --font-ui-body: var(--ghrah-ui-font-size-body, 0.875rem);
  --radius-chat-card: 0.875rem;
  --color-surface: var(--ghrah-ui-color-surface, light-dark(#ffffff, #171a18));
  --color-surface-2: var(--ghrah-ui-color-field, light-dark(#f4f1e8, #1f2320));
  --color-surface-3: var(--ghrah-ui-color-hover, light-dark(#ebe7db, #262b27));
  --color-border: var(--ghrah-ui-color-border, light-dark(#e2ded2, #2b302c));
  --color-border-strong: var(--ghrah-ui-color-border-strong, light-dark(#c9c5b7, #3e443f));
  --color-text: var(--ghrah-ui-color-text, light-dark(#1b1a17, #ecede8));
  --color-text-muted: var(--ghrah-ui-color-text-muted, light-dark(#56544e, #a9ada6));
  --color-text-subtle: #7e7b73;
  --color-selected-line: var(--ghrah-ui-color-focus, light-dark(#1b1a17, #86b7c2));
  --color-danger: var(--ghrah-ui-color-danger, light-dark(#b23a2e, #e08a80));
  --color-success: #2c7a55;
  --color-warn: #8a6a1f;
  --color-action: var(--ghrah-ui-color-accent, light-dark(#1b1a17, #e9eae4));
  --color-on-action: var(--ghrah-ui-color-on-accent, light-dark(#fbfbf7, #141614));
  --room-dialog-message: #5f6776;
  color-scheme: light;
  color: var(--color-text);
  font-family: var(--ghrah-ui-font-family, system-ui, sans-serif);
}
.dark .room-card-surface,
[data-theme="dark"] .room-card-surface,
.room-card-surface[data-theme="dark"] {
${darkSurface}
}
@media (prefers-color-scheme: dark) {
  .room-card-surface:not([data-theme="light"], [data-theme="light"] *) {
    ${darkSurface}
  }
}
`;

export const contentStyles = `
.room-entry-content {
  overflow-wrap: anywhere;
}
.entry-block,
.block-tool,
.block-reasoning {
  margin-block: 0.125rem;
}
pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.block-error {
  color: var(--color-danger);
}
.markdown-body {
  min-inline-size: 0;
  overflow-x: auto;
}

.markdown-body p {
  margin: 0.125rem 0;
}
.markdown-body pre {
  background: var(--color-surface-2);
  padding: 0.25rem 0.5rem;
  border-radius: 0.25rem;
  font-size: 0.875rem;
  overflow-x: auto;
}

/* 列表：UnoCSS preflight 会重置 list-style 与缩进，此处恢复 */
.markdown-body ul {
  margin: 0.25rem 0;
  padding-left: 1.25rem;
  list-style-type: disc;
}
.markdown-body ol {
  margin: 0.25rem 0;
  padding-left: 1.25rem;
  list-style-type: decimal;
}
.markdown-body li {
  margin: 0.125rem 0;
}

/* 行内 code（pre 内的 code 由 pre 自身提供背景，去重） */
.markdown-body code {
  font-family: var(--ghrah-ui-font-family-mono, monospace);
  background: var(--color-surface-2);
  border-radius: 0.25rem;
  padding: 0 0.25rem;
  font-size: 0.875rem;
}
.markdown-body pre code {
  background: transparent;
  padding: 0;
}

.markdown-body a {
  text-decoration: underline;
}

.markdown-body :is(h1, h2, h3, h4) {
  font-weight: 600;
  margin: 0.25rem 0;
}
.markdown-body h1 {
  font-size: 1.125rem;
}
.markdown-body h2 {
  font-size: 1rem;
}
.markdown-body :is(h3, h4) {
  font-size: 0.9375rem;
}

.markdown-body blockquote {
  margin: 0.25rem 0;
  padding-left: 0.5rem;
  border-left: 3px solid var(--color-border-strong);
}

.markdown-body table {
  border-collapse: collapse;
  margin: 0.25rem 0;
  font-size: 0.875rem;
}
.markdown-body :is(th, td) {
  border: 1px solid var(--color-border-strong);
  padding: 0.25rem 0.5rem;
}
.markdown-body th {
  background: var(--color-surface-2);
}

.block-video-fallback {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
}

.block-video-error {
  color: var(--color-danger);
  font-size: var(--font-ui-note);
}
`;
