export const shellStyles = `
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
  background: #fcfaf4;
  color: #1b1a17;
  font: 0.875rem/1.45 system-ui, sans-serif;
}
.core-ability-overlay[open] { display: grid; grid-template-rows: auto minmax(0, 1fr); }
.core-ability-overlay .ability-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  padding: 0.75rem clamp(1rem, 4vw, 3rem);
  background: #f0ede4;
  border-block-end: 1px solid #e2ded2;
}
.core-ability-overlay .ability-header h1 { font-size: 1.375rem; margin: 0; }
.core-ability-overlay .ability-header button { font: inherit; cursor: pointer; }
.core-ability-overlay .core-ability-page { overflow: auto; }
@media (prefers-color-scheme: dark) {
  .core-ability-overlay { background: #101312; color: #ecede8; color-scheme: dark; }
  .core-ability-overlay .ability-header { background: #0a0d0c; border-color: #2b302c; }
}
`;
