export const detailStyles = `
@scope (.core-ability-page) {
  .ability-detail {
    display: flex;
    min-width: 0;
    flex-direction: column;
    gap: 0.75rem;
  }

  .ability-detail-note,
  .ability-verify,
  .ability-verify p,
  .ability-detail-alert p {
    margin: 0;
  }

  .ability-detail-note,
  .ability-verify {
    color: var(--color-text-muted);
    font-size: 0.75rem;
    line-height: var(--leading-note);
  }

  .ability-member-tabs {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--ghrah-ui-space-text-1, 0.125em);
    padding: var(--ghrah-ui-space-text-1, 0.125em);
    border-radius: var(--radius-md);
    background: var(--color-surface-2);
  }

  .ability-member-tab {
    display: inline-flex;
    align-items: center;
    gap: var(--ghrah-ui-space-text-3, 0.375em);
    padding: var(--ghrah-ui-space-text-2, 0.25em) var(--ghrah-ui-space-text-5, 0.625em);
    border: none;
    border-radius: 0.25rem;
    background: transparent;
    color: var(--color-text-muted);
    font-size: 0.75rem;
    cursor: pointer;
  }

  .ability-member-tab:hover {
    color: var(--color-text);
  }

  .ability-member-tab[aria-selected="true"] {
    background: var(--color-surface);
    color: var(--color-text);
    font-weight: 600;
  }

  .ability-member-tab-count {
    color: var(--color-text-subtle);
    font-variant-numeric: tabular-nums;
  }

  .ability-member-tab[aria-selected="true"] .ability-member-tab-count {
    color: var(--color-text-muted);
  }

  .ability-member-meta {
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.25rem;
    margin-inline-start: auto;
    padding-inline-end: 0.375rem;
    color: var(--color-text-subtle);
    font-size: 0.6875rem;
  }

  /* ── 每个成员一块：标识行 + 描述 + 标签-值事实表 ── */
  .ability-ops {
    display: flex;
    flex-direction: column;
  }

  .ability-op {
    display: flex;
    min-width: 0;
    flex-direction: column;
    gap: 0.375rem;
    padding: 0.75rem 0;
    border-top: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  }

  .ability-ops > .ability-op:first-child {
    padding-top: 0.25rem;
    border-top: none;
  }

  .ability-op-head {
    display: flex;
    min-width: 0;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.5rem;
  }

  .ability-op-key {
    padding: 0 var(--ghrah-ui-space-text-3, 0.375em);
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    border-radius: 0.25rem;
    background: var(--color-surface-2);
    color: var(--color-text-muted);
    font-size: 0.6875rem;
    line-height: 1.5;
  }

  .ability-op-title {
    margin: 0;
    color: var(--color-text);
    font-size: 0.875rem;
    font-weight: 600;
  }

  .ability-op-badges {
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.25rem;
    margin-inline-start: auto;
  }

  .ability-op-desc {
    margin: 0;
    color: var(--color-text-muted);
    font-size: 0.75rem;
    line-height: var(--leading-note);
  }

  .ability-op-facts {
    display: flex;
    flex-direction: column;
    gap: 0.3125rem;
    margin: 0.125rem 0 0;
  }

  .ability-op-facts > div {
    display: grid;
    grid-template-columns: 3.5rem minmax(0, 1fr);
    align-items: start;
    gap: 0.75rem;
  }

  .ability-op-facts-solo {
    margin: 0;
  }

  .ability-op-facts dt {
    padding-top: 0.0625rem;
    color: var(--color-text-subtle);
    font-size: 0.6875rem;
    line-height: 1.5;
  }

  .ability-op-facts dd {
    display: flex;
    min-width: 0;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.25rem;
    margin: 0;
  }

  .ability-op-note {
    color: var(--color-text-subtle);
    font-size: 0.6875rem;
  }

  .ability-op-entry {
    gap: 0.375rem;
    color: var(--color-text-subtle);
    font-size: 0.6875rem;
  }

  .ability-op-entry code {
    color: var(--color-text-muted);
    font-size: 0.6875rem;
  }

  /* ── 小块标签 ── */
  .ability-chip {
    display: inline-flex;
    align-items: center;
    gap: 0.1875rem;
    padding: 0 0.3125rem;
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    border-radius: 0.25rem;
    background: var(--color-surface-2);
    color: var(--color-text-muted);
    font-size: 0.6875rem;
    line-height: 1.5;
    white-space: nowrap;
  }

  .ability-chip-mcp {
    border-color: color-mix(in srgb, var(--color-ac-converse) 45%, var(--color-border));
    background: color-mix(in srgb, var(--color-ac-converse) 14%, var(--color-surface));
    color: var(--color-ac-converse);
  }

  .ability-chip[data-tone="on"] {
    border-color: color-mix(in srgb, var(--color-success) 45%, var(--color-border));
    background: color-mix(in srgb, var(--color-success) 12%, var(--color-surface));
    color: var(--color-success);
  }

  .ability-chip-action {
    cursor: pointer;
    border-style: dashed;
  }

  .ability-chip-action:hover {
    border-color: var(--color-border-strong);
    color: var(--color-text);
  }

  .ability-chip[data-tone="off"] {
    border-color: var(--color-border-strong);
    color: var(--color-text-subtle);
  }

  .ability-schema-chip {
    display: inline-flex;
    align-items: baseline;
    gap: 0.1875rem;
    padding: 0 0.3125rem;
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    border-radius: 0.25rem;
    color: var(--color-text-muted);
    font-size: 0.6875rem;
    line-height: 1.5;
    white-space: nowrap;
  }

  .ability-schema-chip em {
    color: var(--color-text-subtle);
    font-style: normal;
  }

  .ability-schema-chip[data-required="true"] {
    border-color: var(--color-border-strong);
    color: var(--color-text);
    font-weight: 600;
  }

  .ability-verify {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
  }

  .ability-verify ul {
    display: flex;
    flex-direction: column;
    gap: 0.125rem;
    margin: 0.25rem 0 0;
    padding: 0;
    list-style: none;
  }

  .ability-detail-alert {
    display: flex;
    min-width: 0;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.5rem 0.75rem;
    color: var(--color-danger);
    font-size: 0.75rem;
  }
}
`;
