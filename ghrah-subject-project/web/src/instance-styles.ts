export const instanceStyles = `
@scope (.instance-profile-control) {
  :scope {
    position: relative;
    display: flex;
    min-width: 0;
    box-sizing: border-box;
    align-items: center;
    gap: 0.875rem;
    padding: 0.75rem 0.625rem 0.75rem 0;
    border-top: 1px solid var(--project-border);
    border-right: 1px solid var(--project-border);
    background: var(--project-canvas);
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
    bottom: calc(100% + 0.5rem);
    left: 0;
    z-index: 45;
    display: grid;
    width: min(24rem, calc(100vw - 1.25rem));
    max-height: calc(100dvh - 6rem);
    overflow: auto;
    overscroll-behavior: contain;
    box-sizing: border-box;
    padding: 0.5rem;
    border: 1px solid var(--project-border);
    border-radius: 0.875rem;
    background: var(--project-profile-menu, var(--project-surface));
    box-shadow: 0 0.75rem 2rem rgb(0 0 0 / 22%);
  }

  .instance-menu-header {
    display: flex;
    min-width: 0;
    align-items: center;
    gap: 0.5rem;
    padding: 1rem 0.75rem;
    margin-bottom: 0.125rem;
    border-bottom: 1px solid var(--project-border);
  }

  .instance-menu-list {
    display: grid;
    gap: 0.125rem;
  }

  .instance-menu-identity {
    display: grid;
    min-width: 0;
    gap: 0.125rem;
  }

  .instance-menu-name {
    overflow: hidden;
    color: var(--project-text);
    font-size: 1.1875rem;
    font-weight: 700;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .instance-menu-status {
    display: flex;
    min-width: 0;
    align-items: center;
    gap: 0.3125rem;
    color: var(--project-muted);
    font-size: 1rem;
  }

  .instance-menu-state { flex: 0 0 2.2em; }

  .instance-menu-status code {
    overflow: hidden;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .instance-menu-item {
    display: flex;
    width: 100%;
    align-items: center;
    gap: 0.875rem;
    min-height: 3.125rem;
    padding: 0.625rem 1rem;
    border: 0;
    border-radius: 0.4375rem;
    background: transparent;
    color: var(--project-text);
    cursor: pointer;
    font-size: 1.125rem;
    text-align: left;
  }

  .instance-menu-item:hover,
  .instance-menu-item:focus-visible {
    background: var(--project-hover);
  }

  .instance-menu-glyph {
    display: grid;
    width: 1.125rem;
    flex: 0 0 1.125rem;
    place-items: center;
    color: var(--project-muted);
    font-size: 0.75rem;
  }

  .instance-menu-label {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .instance-menu-separator {
    height: 1px;
    margin: 0.25rem 0.5rem;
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

  .instance-profile-copy {
    display: grid;
    min-width: 0;
    flex: 1;
    gap: 0.125rem;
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
    font-size: 1.1875rem;
    font-weight: 700;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .instance-address {
    display: flex;
    align-items: center;
    gap: 0.3125rem;
    color: var(--project-muted);
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 1rem;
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
    padding: 0.125rem 0.25rem;
    border: 1px solid var(--project-border-strong);
    border-radius: 0.25rem;
    background: var(--project-surface);
    color: var(--project-text);
    font-size: 0.875rem;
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
    bottom: calc(100% + 0.5rem);
    left: 0.625rem;
    z-index: 35;
    display: grid;
    width: min(23rem, calc(100vw - 1.25rem));
    box-sizing: border-box;
    gap: 0.625rem;
    padding: 0.75rem;
    border: 1px solid var(--project-border);
    border-radius: 0.625rem;
    background: var(--project-surface);
    box-shadow: 0 0.75rem 2rem rgba(32, 38, 51, 0.18);
  }

  .instance-connection-heading {
    display: flex;
    align-items: center;
    gap: 0.4375rem;
    color: var(--project-text);
    font-size: 0.875rem;
  }

  .instance-connection-popover code {
    overflow-wrap: anywhere;
    color: var(--project-muted);
    font-size: 0.75rem;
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
    outline: 2px solid #6875d8;
    outline-offset: 2px;
  }
  .instance-connection-action {
    padding: 0.375rem;
    border: 1px solid var(--project-border-strong);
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
