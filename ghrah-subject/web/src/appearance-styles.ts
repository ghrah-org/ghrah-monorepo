export const appearanceStyles = `
.instance-appearance {
  display: grid;
  gap: var(--ghrah-ui-space-4, 1rem);
  max-inline-size: 42rem;
  overflow-wrap: anywhere;
}
.instance-appearance fieldset {
  display: grid;
  min-inline-size: 0;
  gap: var(--ghrah-ui-space-3, 0.75rem);
  margin: 0;
  padding: var(--ghrah-ui-space-4, 1rem);
  border: var(--ghrah-ui-border-width, 1px) solid var(--settings-border);
  border-radius: var(--ghrah-ui-radius-lg, 0.75rem);
  background: var(--settings-card);
}
.instance-appearance legend {
  padding-inline: var(--ghrah-ui-space-text-3, 0.375em);
  font-size: var(--ghrah-ui-font-size-section-title, 1rem);
  font-weight: 650;
}
.instance-appearance label { display: grid; gap: var(--ghrah-ui-space-text-3, 0.375em); }
.instance-appearance p { margin: 0; }
.instance-appearance :where(select, input, button) { min-inline-size: 0; max-inline-size: 100%; font: inherit; }
.instance-appearance :where(select, button),
.instance-appearance input::file-selector-button {
  box-sizing: border-box;
  padding: var(--ghrah-ui-space-text-3, 0.375em) var(--ghrah-ui-space-text-6, 0.75em);
  border: var(--ghrah-ui-border-width, 1px) solid var(--settings-border);
  border-radius: var(--ghrah-ui-radius-sm, 0.25rem);
  background: var(--settings-mark);
  color: inherit;
  font: inherit;
}
.instance-appearance :where(select, fieldset button, input[type="file"]) { justify-self: start; }
.instance-appearance input[type="range"] { margin: 0; accent-color: var(--settings-focus); }
.instance-appearance :where(button, select):enabled,
.instance-appearance input:enabled::file-selector-button { cursor: pointer; }
.instance-appearance button:disabled { opacity: 0.55; }
.instance-appearance [role="alert"] { color: var(--ghrah-ui-color-danger, light-dark(#b23a2e, #e08a80)); }
.appearance-hint { color: var(--settings-muted); font-size: var(--ghrah-ui-font-size-secondary, 0.8125rem); }
.appearance-preview {
  overflow: hidden;
  aspect-ratio: 3 / 1;
  border: var(--ghrah-ui-border-width, 1px) solid var(--settings-border);
  border-radius: var(--ghrah-ui-radius-md, 0.5rem);
  background: var(--settings-bg);
}
.appearance-preview img { display: block; inline-size: 100%; block-size: 100%; object-fit: cover; }
.appearance-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: var(--ghrah-ui-space-text-4, 0.5em);
}
.instance-appearance .appearance-actions button[type="submit"] {
  background: var(--ghrah-ui-color-accent, light-dark(#1b1a17, #e9eae4));
  color: var(--ghrah-ui-color-on-accent, light-dark(#fbfbf7, #141614));
}
`;
