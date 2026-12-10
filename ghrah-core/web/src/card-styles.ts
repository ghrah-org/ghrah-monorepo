export const cardStyles = `
@scope (.core-ability-page) {
  .ability-package {
    min-width: 0;
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    border-radius: var(--radius-lg);
    background: var(--color-surface);
  }

  .ability-package[data-open="true"] {
    border-color: var(--color-border-strong);
  }

  .ability-package-head {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--ghrah-ui-space-text-6, 0.75em);
    width: 100%;
    padding: 0.625rem 0.75rem;
    border: none;
    border-radius: var(--radius-lg);
    background: transparent;
    color: inherit;
    text-align: left;
    cursor: pointer;
  }

  .ability-package-head:hover {
    background: var(--color-surface-2);
    border-radius: var(--radius-lg);
  }

  .ability-package-tile {
    display: grid;
    place-items: center;
    width: 2.125rem;
    height: 2.125rem;
    border: var(--ghrah-ui-border-width, 1px) solid color-mix(in srgb, hsl(var(--pkg-hue) 45% 52%) 32%, var(--color-border));
    border-radius: 0.4375rem;
    background: color-mix(in srgb, hsl(var(--pkg-hue) 45% 52%) 15%, var(--color-surface-2));
    color: var(--color-text);
    font-size: 0.75rem;
    font-weight: 700;
    letter-spacing: 0.01em;
  }

  .ability-package-id {
    display: flex;
    min-width: 0;
    flex-direction: column;
    gap: 0.125rem;
  }

  .ability-package-titleline {
    display: flex;
    min-width: 0;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.4375rem;
  }

  .ability-package-title {
    overflow: hidden;
    color: var(--color-text);
    font-size: 0.9375rem;
    font-weight: 600;
    letter-spacing: -0.005em;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .ability-package-sub {
    display: flex;
    min-width: 0;
    align-items: center;
    gap: var(--ghrah-ui-space-text-3, 0.375em);
    color: var(--color-text-subtle);
    font-size: 0.75rem;
  }

  .ability-package-sub code {
    overflow: hidden;
    color: var(--color-text-muted);
    font-size: var(--font-ui-code);
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .ability-package-sep {
    opacity: 0.6;
  }

  .ability-pill {
    display: inline-flex;
    flex: none;
    align-items: center;
    gap: var(--ghrah-ui-space-text-2, 0.25em);
    min-block-size: 1.125rem;
    padding: var(--ghrah-ui-space-text-1, 0.125em) var(--ghrah-ui-space-text-4, 0.5em);
    border: var(--ghrah-ui-border-width, 1px) solid transparent;
    border-radius: 999px;
    background: var(--color-surface-3);
    color: var(--color-text-muted);
    font-size: 0.6875rem;
    font-weight: 600;
    line-height: var(--leading-tight);
    white-space: nowrap;
  }

  .ability-pill-warn {
    border-color: color-mix(in srgb, var(--color-warn) 45%, transparent);
    background: color-mix(in srgb, var(--color-warn) 16%, var(--color-surface));
    color: var(--color-warn);
  }

  .ability-package-meta {
    display: flex;
    align-items: center;
    gap: 0.75rem;
    color: var(--color-text-subtle);
    font-size: 0.75rem;
    white-space: nowrap;
  }

  .ability-package-chevron {
    flex: none;
    transition: transform 160ms ease;
  }

  .ability-package[data-open="true"] > .ability-package-head .ability-package-chevron {
    transform: rotate(180deg);
  }

  .ability-package-body {
    display: flex;
    min-width: 0;
    flex-direction: column;
    gap: var(--spacing-2);
    padding: 0.875rem 0.875rem 1rem;
    border-top: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  }

  .ability-version-list {
    display: flex;
    min-width: 0;
    flex-direction: column;
    gap: var(--spacing-2);
    margin: 0;
    padding: 0;
    list-style: none;
  }

  .ability-version {
    min-width: 0;
  }

  .ability-version-head {
    display: flex;
    min-width: 0;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-2);
    width: 100%;
    padding: var(--spacing-2);
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    border-radius: var(--radius-md);
    background: var(--color-surface-2);
    color: inherit;
    font-size: var(--font-ui-note);
    text-align: left;
    cursor: pointer;
  }

  .ability-version-head:hover {
    border-color: var(--color-border-strong);
  }

  .ability-version-head[aria-expanded="true"] .ability-package-chevron {
    transform: rotate(180deg);
  }

  .ability-version-name {
    color: var(--color-text);
    font-weight: 600;
  }

  .ability-version-meta {
    margin-left: auto;
    color: var(--color-text-subtle);
    font-size: var(--font-ui-eyebrow);
  }

  .ability-version-body {
    min-width: 0;
    padding: var(--spacing-2) var(--spacing-2) 0;
  }
}
`;
