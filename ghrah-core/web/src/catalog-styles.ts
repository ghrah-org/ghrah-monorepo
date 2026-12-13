export const catalogStyles = `
@scope (.core-ability-page) {
  .ability-catalog {
    display: flex;
    width: 100%;
    max-width: 62rem;
    min-width: 0;
    flex-direction: column;
    gap: 0.875rem;
    margin-inline: auto;
    color: var(--color-text);
    font-size: var(--font-ui-body);
    overflow-wrap: anywhere;
  }

  .ability-overview {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.875rem 1.25rem;
    padding: 0.8125rem 0.875rem 0.8125rem 1rem;
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    border-radius: var(--radius-lg);
    background: var(--color-surface);
  }

  .ability-overview-main {
    display: flex;
    min-width: 0;
    align-items: center;
    gap: var(--spacing-2);
  }

  .ability-overview-dot {
    flex: none;
    width: 0.5rem;
    height: 0.5rem;
    border-radius: 999px;
    background: var(--color-text-subtle);
  }

  .ability-overview-dot.is-ready {
    background: var(--color-success);
  }

  .ability-overview-title {
    margin: 0;
    font-size: var(--font-ui-body);
    font-weight: 600;
  }

  .ability-overview-sub {
    margin: 0;
    color: var(--color-text-muted);
    font-size: var(--font-ui-note);
  }

  .ability-overview-side {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-2);
  }

  .ability-stat {
    display: inline-flex;
    align-items: baseline;
    gap: 0.3125rem;
    padding: 0.1875rem 0.5rem;
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    border-radius: var(--radius-md);
    background: var(--color-surface-2);
    color: var(--color-text-muted);
    font-size: var(--font-ui-note);
  }

  .ability-stat b {
    color: var(--color-text);
    font-variant-numeric: tabular-nums;
  }

  .ability-stat-warn {
    border-color: color-mix(in srgb, var(--color-warn) 45%, transparent);
    background: color-mix(in srgb, var(--color-warn) 12%, var(--color-surface));
    color: var(--color-warn);
  }

  .ability-stat-warn b {
    color: var(--color-warn);
  }

  .ability-notice {
    margin: 0;
    padding: var(--spacing-2) var(--spacing-3);
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    border-radius: var(--radius-md);
    background: var(--color-surface-2);
    color: var(--color-text-muted);
    font-size: var(--font-ui-note);
    line-height: var(--leading-note);
  }

  .ability-notice-alert {
    border-color: var(--color-danger);
    background: color-mix(in srgb, var(--color-danger) 12%, var(--color-surface));
    color: var(--color-danger);
  }

  .ability-toolbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-2);
  }

  .ability-search {
    flex: 1 1 12rem;
    max-width: 20rem;
    min-width: 10rem;
  }

  .ability-filter {
    display: inline-flex;
    gap: var(--ghrah-ui-space-text-1, 0.125em);
    padding: var(--ghrah-ui-space-text-1, 0.125em);
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    border-radius: var(--radius-md);
    background: var(--color-surface-2);
  }

  .ability-view {
    margin-inline-start: auto;
  }

  .ability-filter-button {
    padding: var(--ghrah-ui-space-text-2, 0.25em) var(--ghrah-ui-space-text-5, 0.625em);
    border: none;
    border-radius: 0.25rem;
    background: transparent;
    color: var(--color-text-muted);
    font-size: var(--font-ui-note);
    cursor: pointer;
  }

  .ability-filter-button:hover {
    color: var(--color-text);
  }

  .ability-filter-button[aria-pressed="true"] {
    background: var(--color-surface);
    color: var(--color-text);
    font-weight: 600;
  }

  .ability-listhead {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: var(--spacing-2);
  }

  .ability-listhead h2 {
    margin: 0;
    color: var(--color-text-muted);
    font-size: var(--font-ui-note);
    font-weight: 600;
  }

  .ability-sort {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    color: var(--color-text-subtle);
    font-size: var(--font-ui-eyebrow);
  }

  .ability-sort-button {
    padding: 0 var(--ghrah-ui-space-text-3, 0.375em);
    border: none;
    border-radius: 0.25rem;
    background: transparent;
    color: var(--color-text-muted);
    font-size: var(--font-ui-eyebrow);
    cursor: pointer;
  }

  .ability-sort-button[aria-pressed="true"] {
    background: var(--color-surface-3);
    color: var(--color-text);
    font-weight: 600;
  }

  .ability-section {
    display: flex;
    min-width: 0;
    flex-direction: column;
    gap: var(--spacing-2);
  }

  .ability-host, .ability-host-policy {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-2);
    padding: 0.625rem 0.75rem;
    background: var(--color-surface-2);
    border-radius: var(--radius-md);
    font-size: var(--font-ui-note);
  }

  .ability-host-meta, .ability-host-policy p, .ability-host-policy div {
    width: 100%;
    margin: 0;
    color: var(--color-text-muted);
  }

  .ability-host-policy { margin-bottom: var(--spacing-2); }
  .ability-host strong { font-size: var(--font-ui-body); color: var(--color-text); }
  .ability-section-head {
    display: flex;
    flex: 1;
    flex-wrap: wrap;
    min-width: 0;
    align-items: center;
    gap: 0.375rem;
    margin: 0;
    padding: 0.375rem 0.25rem;
    border: none;
    border-radius: var(--radius-md);
    background: transparent;
    color: var(--color-text-muted);
    font-size: var(--font-ui-eyebrow);
    font-weight: 600;
    text-align: left;
    cursor: pointer;
  }

  .ability-section-chevron {
    flex: none;
    transition: transform 160ms ease;
  }

  .ability-section-head[aria-expanded="false"] .ability-section-chevron {
    transform: rotate(-90deg);
  }

  .ability-section-count {
    color: var(--color-text-subtle);
    font-variant-numeric: tabular-nums;
    font-weight: 500;
  }

  .ability-groups {
    display: flex;
    min-width: 0;
    flex-direction: column;
    gap: var(--spacing-2);
    margin: 0;
    padding: 0;
    list-style: none;
  }

  .ability-empty {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: var(--spacing-2);
    padding: var(--spacing-4);
    border: var(--ghrah-ui-border-width, 1px) dashed var(--color-border-strong);
    border-radius: var(--radius-md);
    color: var(--color-text-muted);
    font-size: var(--font-ui-note);
    text-align: center;
  }

  .ability-empty p {
    margin: 0;
  }
}
`;
