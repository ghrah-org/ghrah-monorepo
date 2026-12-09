export const messageInputStyles = `
@scope (.room-message-input) {
  :scope {
    display: grid;
    gap: var(--ghrah-ui-space-text-4, 0.5em);
    box-sizing: border-box;
    min-inline-size: 0;
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border-strong);
    border-radius: var(--radius-chat-card);
    padding: var(--ghrah-ui-space-text-6, 0.75em) var(--spacing-3);
    background: var(--color-surface);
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
    min-block-size: 2.5rem;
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
    background: var(--color-action);
    color: var(--color-on-action);
    font-weight: 600;
  }

  button[type="submit"]:hover:enabled { background: color-mix(in srgb, var(--color-action) 85%, var(--color-surface)); }
  p { margin: 0; color: var(--color-text-muted); font-size: var(--font-ui-note); overflow-wrap: anywhere; }
  p[role="alert"] { color: var(--color-danger); }

  @media (height < 36rem) {
    :scope { padding-block: var(--ghrah-ui-space-text-3, 0.375em); }
  }
}
`;
