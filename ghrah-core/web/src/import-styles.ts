export const importStyles = `
@scope (.core-ability-page) {
.import-scrim {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: grid;
  padding: 1.5rem;
  place-items: center;
  background: color-mix(in srgb, var(--color-bg) 78%, transparent);
}

.import-dialog {
  display: flex;
  width: min(30rem, 100%);
  flex-direction: column;
  gap: 0.75rem;
  padding: 1rem 1.125rem;
  border: var(--ghrah-ui-border-width, 1px) solid var(--color-border-strong);
  border-radius: var(--radius-lg);
  background: var(--color-surface);
}

.import-head h3 {
  margin: 0;
  font-size: 0.9375rem;
  font-weight: 600;
}

.import-hint {
  margin: 0.25rem 0 0;
  color: var(--color-text-muted);
  font-size: 0.75rem;
}

.import-drop {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.25rem;
  padding: 1.25rem 1rem;
  border: var(--ghrah-ui-border-width, 1px) dashed var(--color-border-strong);
  border-radius: var(--radius-md);
  background: var(--color-surface-2);
  cursor: pointer;
  text-align: center;
}

.import-drop[data-dragging="true"] {
  border-color: var(--color-selected-line);
  background: color-mix(in srgb, var(--color-selected-line) 12%, var(--color-surface));
}

.import-drop[data-busy="true"] {
  cursor: progress;
}

.import-file {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
}

.import-drop-title {
  max-width: 100%;
  overflow: hidden;
  color: var(--color-text);
  font-size: 0.8125rem;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.import-drop-sub {
  color: var(--color-text-subtle);
  font-size: 0.6875rem;
}

.import-error {
  margin: 0;
  color: var(--color-danger);
  font-size: 0.75rem;
}

.import-progress {
  margin: 0;
  color: var(--color-text-muted);
  font-size: 0.75rem;
  font-variant-numeric: tabular-nums;
}

.import-actions {
  display: flex;
  justify-content: flex-end;
  gap: 0.5rem;
}
}
`;
