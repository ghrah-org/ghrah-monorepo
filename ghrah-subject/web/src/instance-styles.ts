export const instanceStyles = `
@scope (.instance-profile-control) {
  :scope {
    --instance-space-text-1: var(--ghrah-ui-space-text-1, 0.125em);
    --instance-space-text-2: var(--ghrah-ui-space-text-2, 0.25em);
    --instance-space-text-3: var(--ghrah-ui-space-text-3, 0.375em);
    --instance-space-text-4: var(--ghrah-ui-space-text-4, 0.5em);
    --instance-space-text-5: var(--ghrah-ui-space-text-5, 0.625em);
    --instance-space-text-6: var(--ghrah-ui-space-text-6, 0.75em);

    position: relative;
    display: flex;
    min-width: 0;
    box-sizing: border-box;
    align-items: center;
    gap: var(--instance-space-text-4);
    padding-block: var(--instance-space-text-3);
    padding-inline: 0 var(--instance-space-text-4);
    border-top: var(--project-border-width, 1px) solid var(--project-border);
    border-right: var(--project-border-width, 1px) solid var(--project-border);
    background: var(--project-canvas);
  }

  :where(
    .instance-display-name,
    .instance-address,
    .instance-name-input,
    .instance-menu-item,
    .instance-connection-action
  ) {
    font: inherit;
  }

  :where(.instance-address, .instance-menu-status, .instance-connection-popover code) {
    font-size: var(--project-font-size-secondary, 0.8125rem);
  }

  :where(.instance-address, .instance-menu-status code, .instance-connection-popover code) {
    font-family: var(--ghrah-ui-font-family-mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  }

  .instance-avatar-button {
    position: relative;
    display: grid;
    flex: 0 0 var(--project-rail-width, 4rem);
    place-items: center;
    padding: 0;
    border: 0;
    background: transparent;
    cursor: pointer;
  }

  .instance-menu-trigger {
    display: grid;
    width: 2rem;
    height: 2rem;
    flex: 0 0 2rem;
    padding: 0;
    place-items: center;
    border: 0;
    border-radius: 0.4375rem;
    background: transparent;
    color: var(--project-muted);
    cursor: pointer;
    font-size: 1rem;
    line-height: 1;
  }

  .instance-menu-trigger:hover {
    background: var(--project-hover);
    color: var(--project-text);
  }

  .instance-menu {
    position: absolute;
    bottom: calc(100% + var(--instance-space-text-3));
    left: 0;
    z-index: 45;
    display: grid;
    inline-size: min(24em, calc(100vw - 1.25rem));
    max-height: calc(100dvh - 6rem);
    overflow: auto;
    overscroll-behavior: contain;
    box-sizing: border-box;
    padding: var(--instance-space-text-3);
    border: var(--project-border-width, 1px) solid var(--project-border);
    border-radius: 0.875rem;
    background: var(--project-profile-menu, var(--project-surface));
    box-shadow: 0 0.75rem 2rem rgb(0 0 0 / 22%);
  }

  .instance-menu-header {
    display: flex;
    min-width: 0;
    align-items: center;
    gap: var(--instance-space-text-5);
    padding: var(--instance-space-text-4) var(--instance-space-text-5);
    margin-block-end: var(--instance-space-text-1);
    border-bottom: var(--project-border-width, 1px) solid var(--project-border);
  }

  .instance-menu-list {
    display: grid;
    gap: var(--instance-space-text-1);
  }

  .instance-menu-identity {
    display: grid;
    min-width: 0;
    flex: 1;
    gap: var(--instance-space-text-1);
  }

  .instance-menu-name {
    overflow: hidden;
    color: var(--project-text);
    font-weight: 700;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .instance-menu-status {
    display: flex;
    min-width: 0;
    align-items: center;
    gap: var(--instance-space-text-3);
    color: var(--project-muted);
  }

  .instance-menu-state {
    flex: none;
    white-space: nowrap;
  }

  .instance-menu-status code {
    min-inline-size: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .instance-menu-item {
    display: flex;
    inline-size: 100%;
    min-block-size: 2rem;
    align-items: center;
    gap: var(--instance-space-text-5);
    padding: var(--instance-space-text-4) var(--instance-space-text-6);
    border: 0;
    border-radius: 0.4375rem;
    background: transparent;
    color: var(--project-text);
    cursor: pointer;
    text-align: left;
  }

  .instance-menu-item:hover,
  .instance-menu-item:focus-visible {
    background: var(--project-hover);
  }

  .instance-menu-glyph {
    display: grid;
    flex: 0 0 1.25em;
    place-items: center;
    color: var(--project-muted);
    font-size: 0.875em;
  }

  .instance-menu-label {
    min-inline-size: 0;
    overflow-wrap: anywhere;
  }

  .instance-menu-separator {
    height: var(--project-border-width, 1px);
    margin: var(--instance-space-text-2) var(--instance-space-text-4);
    background: var(--project-border);
  }

  .instance-avatar {
    position: relative;
    display: grid;
    inline-size: var(--project-avatar-size, 2.875rem);
    block-size: var(--project-avatar-size, 2.875rem);
    flex: 0 0 auto;
    place-items: center;
    border-radius: 50%;
    background: #5967cf;
    color: #fff;
    font-size: 1.25rem;
    font-weight: 800;
  }

  .instance-menu-header .instance-avatar {
    inline-size: 2.375em;
    block-size: 2.375em;
    font-size: 1.125em;
  }

  .instance-profile-copy {
    display: grid;
    min-width: 0;
    flex: 1;
    gap: var(--instance-space-text-1);
  }

  .instance-display-name,
  .instance-address {
    min-width: 0;
    padding: 0;
    border: 0;
    background: transparent;
    cursor: pointer;
    text-align: left;
  }

  .instance-display-name {
    overflow: hidden;
    color: var(--project-text);
    font-weight: 700;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .instance-address {
    display: flex;
    align-items: center;
    gap: var(--instance-space-text-3);
    color: var(--project-muted);
  }

  .instance-address > span:last-child {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .instance-name-input {
    min-width: 0;
    width: 100%;
    box-sizing: border-box;
    padding: var(--instance-space-text-1) var(--instance-space-text-3);
    border: var(--project-border-width, 1px) solid var(--project-border-strong);
    border-radius: var(--project-radius-sm, 0.25rem);
    background: var(--project-surface);
    color: var(--project-text);
    font-weight: 700;
  }

  .instance-status-dot {
    width: 0.5rem;
    height: 0.5rem;
    flex: 0 0 0.5rem;
    border: 0.125rem solid var(--project-canvas);
    border-radius: 50%;
    background: #9ca3af;
  }


  .instance-address:hover,
  .instance-display-name:hover {
    color: #4f5fc7;
  }

  .instance-connection-popover {
    position: absolute;
    bottom: calc(100% + var(--instance-space-text-3));
    left: var(--instance-space-text-4);
    z-index: 35;
    display: grid;
    inline-size: min(23em, calc(100vw - 1.25rem));
    box-sizing: border-box;
    gap: var(--instance-space-text-4);
    padding: var(--instance-space-text-6);
    border: var(--project-border-width, 1px) solid var(--project-border);
    border-radius: 0.625rem;
    background: var(--project-surface);
    box-shadow: 0 0.75rem 2rem rgba(32, 38, 51, 0.18);
  }

  .instance-connection-heading {
    display: flex;
    align-items: center;
    gap: var(--instance-space-text-3);
    color: var(--project-text);
  }

  .instance-connection-popover code {
    overflow-wrap: anywhere;
    color: var(--project-muted);
  }

  .instance-connection-action {
    width: 100%;
    justify-content: center;
  }

  .instance-avatar .instance-status-dot {
    position: absolute;
    inset: auto -0.0625rem -0.0625rem auto;
  }
  .instance-status-dot[data-state=connected] { background: #22c55e; }
  .instance-status-dot:is([data-state=connecting], [data-state=reconnecting]) { background: #eab308; }
  .instance-status-dot:is([data-state=disconnected], [data-state=invalid]) { background: #ef4444; }
  .instance-menu-item:disabled {
    color: var(--project-muted);
    background: transparent;
    cursor: default;
    opacity: 0.65;
  }
  button:focus-visible, input:focus-visible {
    outline: 2px solid var(--project-focus, #6875d8);
    outline-offset: 2px;
  }
  .instance-connection-action {
    padding: var(--instance-space-text-3);
    border: var(--project-border-width, 1px) solid var(--project-border-strong);
    border-radius: 0.4375rem;
    background: var(--project-hover);
    color: var(--project-text);
    cursor: pointer;
  }
  .instance-sr-only {
    position: absolute;
    clip-path: inset(50%);
    overflow: hidden;
    width: 1px;
    height: 1px;
    white-space: nowrap;
  }
}
`;
