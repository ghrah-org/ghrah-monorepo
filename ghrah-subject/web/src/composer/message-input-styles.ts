export const messageInputStyles = `
@scope (.room-message-input) {
  :scope {
    display: grid;
    gap: var(--ghrah-ui-space-text-3, 0.375em);
    box-sizing: border-box;
    min-inline-size: 0;
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border-strong);
    border-radius: var(--radius-chat-card, 1rem);
    padding: 0.75rem 0.875rem 0.5rem;
    background: var(--color-surface);
    box-shadow: 0 0.5rem 1.5rem rgb(9 12 11 / 6%);
    color: var(--color-text);
  }

  :scope:focus-within {
    border-color: var(--color-selected-line);
    outline: var(--ghrah-ui-border-width, 1px) solid var(--color-selected-line);
  }

  .room-message-input-label {
    position: absolute;
    inline-size: 1px;
    block-size: 1px;
    padding: 0;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
  }

  textarea {
    box-sizing: border-box;
    inline-size: 100%;
    min-block-size: 2.75rem;
    max-block-size: min(12rem, 25dvh);
    margin: 0;
    border: 0;
    padding: var(--ghrah-ui-space-text-2, 0.25em) 0;
    overflow: hidden auto;
    scrollbar-width: thin;
    scrollbar-color: var(--color-border-strong) transparent;
    background: transparent;
    color: inherit;
    resize: none;
    font: inherit;
    font-size: var(--ghrah-ui-font-size-body, 0.875rem);
    line-height: var(--ghrah-ui-line-height-body, 1.5);
  }

  textarea:focus { outline: none; }
  textarea::placeholder { color: var(--color-text-muted); opacity: 1; }

  .room-message-input-toolbar, .room-message-input-tools, .pc-target {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--ghrah-ui-space-text-3, 0.375em);
    min-inline-size: 0;
  }

  .room-draft-attachments {
    display: flex;
    flex-wrap: wrap;
    gap: 0.375rem;
    max-block-size: 5.5rem;
    overflow: auto;
    padding: 0.125rem;
  }
  .room-draft-attachment {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--ghrah-ui-space-text-2, 0.25em);
    min-inline-size: 0;
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    border-radius: var(--radius-md);
    padding: var(--ghrah-ui-space-text-2, 0.25em);
    background: var(--color-surface-2);
    overflow-wrap: anywhere;
  }

  .room-message-input-tools:empty { display: none; }
  .pc-target label { color: var(--color-text-muted); font-size: var(--font-ui-note); }
  .pc-target select { max-inline-size: min(15rem, 100%); text-overflow: ellipsis; }

  :is(select, button) {
    box-sizing: border-box;
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    border-radius: var(--radius-md);
    padding: var(--ghrah-ui-space-text-2, 0.25em) var(--ghrah-ui-space-text-5, 0.625em);
    background: var(--color-surface-2);
    color: inherit;
    font: inherit;
    font-size: var(--font-ui-note);
  }

  button { cursor: pointer; }
  :is(select, button):focus-visible { outline: 2px solid var(--color-selected-line); outline-offset: 1px; }
  button:hover:enabled { background: var(--color-surface-3); }
  :is(select, button):disabled { opacity: 0.55; cursor: default; }

  button.room-message-input-icon {
    display: inline-grid;
    place-items: center;
    flex: none;
    inline-size: 2rem;
    block-size: 2rem;
    border-radius: 50%;
    padding: 0;
    font-size: 1.25rem;
    line-height: 1;
  }

  .room-draft-attachment button.room-message-input-icon {
    inline-size: 1.5rem;
    block-size: 1.5rem;
    font-size: 1rem;
  }

  button[type="submit"] {
    margin-inline-start: auto;
    border-color: transparent;
    background: var(--ghrah-ui-color-highlight, #5b6ee1);
    color: var(--ghrah-ui-color-on-highlight, #fff);
    font-weight: 600;
    box-shadow: 0 0.375rem 1rem color-mix(in srgb, var(--ghrah-ui-color-highlight, #5b6ee1) 35%, transparent);
  }

  button[type="submit"]:hover:enabled { background: color-mix(in srgb, var(--ghrah-ui-color-highlight, #5b6ee1) 86%, #000); }
  button[type="submit"]:disabled { box-shadow: none; opacity: 0.45; }
  p { margin: 0; color: var(--color-text-muted); font-size: var(--font-ui-note); overflow-wrap: anywhere; }
  p[role="alert"] { color: var(--color-danger); }

  @media (height < 36rem) {
    :scope { padding-block: var(--ghrah-ui-space-text-3, 0.375em); }
  }

  @container project-chat (width <= 36rem) {
    :scope { padding: 0.375rem; }
    textarea { font-size: max(1rem, var(--font-ui-body)); max-block-size: min(12rem, 24cqh); }
    .room-message-input-toolbar, .room-message-input-tools { flex-wrap: nowrap; }
    .room-message-input-tools, .pc-target { flex: 1; }
    .pc-target { display: grid; grid-template-columns: auto minmax(0, 1fr); }
    .pc-target :is(p, button) { grid-column: 1 / -1; }
    .pc-target select { min-inline-size: 0; inline-size: 100%; min-block-size: 2rem; }
    button.room-message-input-icon { inline-size: 2.5rem; block-size: 2.5rem; }
  }
  @container project-chat (width <= 36rem) and (height < 18rem) {
    textarea { min-block-size: 2rem; max-block-size: 16cqh; }
    .pc-target:has(select + label) { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .pc-target:has(select + label) label { grid-row: 1; }
  }
}
`;
