/** 正式 Room 的会话外框和消息列。卡片和输入构件各自持有内部样式。 */
export const projectRoomStyles = `
@scope (.project-room) {
  :scope {
    --room-column-width: 56rem;
    --room-column-gutter: 1.5rem;
    --room-content-width: min(var(--room-column-width), 100% - 2 * var(--room-column-gutter));
    display: grid;
    grid-template-rows: auto minmax(0, 1fr) auto;
    box-sizing: border-box;
    block-size: 100%;
    min-block-size: 0;
    min-inline-size: 0;
  }

  .project-room-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--spacing-3);
    min-inline-size: 0;
    min-block-size: 4rem;
    padding: 0.75rem 1.25rem;
    box-sizing: border-box;
    border-block-end: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    background: var(--color-surface);
  }

  .project-room-header-main { min-inline-size: 0; }
  .project-room-header :is(h2, p) { margin: 0; }
  .project-room-header h2,
  .project-room-meta {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .project-room-header h2 {
    display: flex;
    align-items: center;
    gap: var(--spacing-2);
    font-size: var(--ghrah-ui-font-size-section-title, 1rem);
    line-height: var(--ghrah-ui-line-height-title, 1.25);
    font-weight: 700;
  }
  .project-room-header h2::before {
    display: grid;
    flex: none;
    place-items: center;
    inline-size: 1.75rem;
    block-size: 1.75rem;
    border-radius: 0.5rem;
    background: color-mix(in srgb, var(--ghrah-ui-color-highlight, #5b6ee1) 16%, var(--color-surface));
    color: var(--ghrah-ui-color-highlight, #5b6ee1);
    content: "#";
    font-size: 0.8125rem;
    font-weight: 800;
  }
  .project-room-header p { color: var(--color-text-muted); font-size: var(--font-ui-note); }
  .project-room-header p.project-room-meta {
    display: inline-flex;
    align-items: center;
    inline-size: fit-content;
    margin-block-start: var(--ghrah-ui-space-text-2, 0.25em);
    padding: 0.0625rem 0.5rem;
    border-radius: 999px;
    background: var(--color-surface-2);
    font-size: var(--ghrah-ui-font-size-caption, 0.75rem);
  }

  .room-human-input, .room-human-input fieldset {
    display: grid;
    gap: var(--spacing-2);
    min-inline-size: 0;
  }
  .room-human-input fieldset {
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border);
    border-radius: var(--radius-md);
    margin: 0;
    padding: var(--spacing-2);
  }
  .room-human-input :is(legend, label) { overflow-wrap: anywhere; }
  .room-human-input label { display: flex; align-items: start; gap: var(--ghrah-ui-space-text-4, 0.5em); }
  .room-human-input small { display: block; color: var(--color-text-muted); }
  .room-human-input :is(p, pre) { margin: 0; overflow-wrap: anywhere; }
  .room-human-input pre { white-space: pre-wrap; }
  .room-human-input :is(textarea, input[type="text"]) {
    min-inline-size: 0;
    font: inherit;
    color: var(--color-text);
    background: var(--color-surface);
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border-strong);
    border-radius: var(--radius-md);
    padding: var(--ghrah-ui-space-text-4, 0.5em);
  }

  :is(.project-room-header, .project-room-pager) button {
    flex: none;
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border-strong);
    border-radius: var(--radius-md);
    padding: var(--ghrah-ui-space-text-3, 0.375em) var(--ghrah-ui-space-text-6, 0.75em);
    background: var(--color-surface);
    color: var(--color-text);
    font: inherit;
    cursor: pointer;
  }

  :is(.project-room-header, .project-room-pager) button:hover:not(:disabled) {
    background: var(--color-surface-2);
  }

  .project-room-header > button {
    border-color: transparent;
    background: transparent;
    color: var(--color-text-muted);
    font-size: var(--font-ui-note);
  }

  .project-room-header > button:hover:not(:disabled) {
    background: var(--color-surface-2);
    color: var(--color-text);
  }

  :is(.project-room-header, .project-room-pager) button:focus-visible {
    outline: 2px solid var(--color-selected-line);
    outline-offset: 2px;
  }

  .project-room-flow { position: relative; min-block-size: 0; min-inline-size: 0; }

  .project-room-history {
    block-size: 100%;
    overflow: hidden auto;
    overscroll-behavior-y: contain;
    scrollbar-width: thin;
    scrollbar-color: var(--color-border-strong) transparent;
    overflow-anchor: none;
  }

  :is(.project-room-column, .project-room-composer) {
    box-sizing: border-box;
    inline-size: var(--room-content-width);
    min-inline-size: 0;
    margin-inline: auto;
  }

  .project-room-column { padding-block: var(--spacing-3); }
  .project-room-entries { margin: 0; padding: 0; list-style: none; }
  .project-room-entries > li + li { margin-block-start: var(--spacing-3); }

  .project-room-pager, .project-room-empty {
    display: grid;
    justify-items: center;
    gap: var(--spacing-2);
    padding-block-end: var(--spacing-3);
    color: var(--color-text-muted);
    font-size: var(--font-ui-note);
  }

  .project-room-empty, .project-room-pager p { margin: 0; }
  .project-room-pager [role="alert"] { color: var(--color-danger); }

  .project-room-empty {
    justify-content: center;
    gap: var(--spacing-3);
    margin-block: 0;
    padding-block: 0;
    text-align: center;
  }

  .project-room-column:has(> .project-room-empty:only-child) {
    display: grid;
    min-block-size: 100%;
    place-content: center;
    justify-items: center;
  }

  .project-room-empty::before {
    display: grid;
    place-items: center;
    inline-size: 2.75rem;
    block-size: 2.75rem;
    border: var(--ghrah-ui-border-width, 1px) solid color-mix(in srgb, var(--ghrah-ui-color-highlight, #5b6ee1) 32%, var(--color-border));
    border-radius: 50%;
    background: color-mix(in srgb, var(--ghrah-ui-color-highlight, #5b6ee1) 12%, var(--color-surface-2));
    color: var(--ghrah-ui-color-highlight, #5b6ee1);
    content: "✳";
    font-size: 1.125rem;
  }

  .room-message-row.project-room-opener {
    grid-template-columns: minmax(0, 1fr) var(--room-avatar-size);
  }

  .project-room-opener .room-message-avatar { grid-area: 1 / 2; }
  .project-room-opener-body {
    grid-area: 1 / 1;
    justify-self: end;
    min-inline-size: 0;
    max-inline-size: 100%;
  }

  .project-room-opener-meta {
    display: flex;
    justify-content: flex-end;
    flex-wrap: wrap;
    gap: 0.375rem;
    margin-block-end: 0.1875rem;
    color: var(--color-text-muted);
    font-size: var(--font-ui-note);
  }

  .project-room-opener-meta strong { color: var(--color-text); }
  .project-room-opener-text {
    margin: 0;
    border-radius: 1rem 1rem 0.25rem 1rem;
    padding: 0.625rem 0.875rem;
    background: var(--ghrah-ui-color-highlight, #5b6ee1);
    color: var(--ghrah-ui-color-on-highlight, #fff);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  .project-room-turn-controls {
    margin-block-start: var(--spacing-2);
  }

  .project-room-turn-controls > .project-room-turn-button {
    box-sizing: border-box;
    inline-size: 2rem;
    padding: 0;
    border: var(--ghrah-ui-border-width, 1px) solid var(--color-border-strong);
    border-radius: var(--radius-md);
  }

  .turn-icon-pause {
    box-sizing: border-box;
    inline-size: 0.625rem;
    block-size: 0.75rem;
    border-inline: 0.1875rem solid currentColor;
  }

  .turn-icon-play {
    inline-size: 0;
    block-size: 0;
    border-block: 0.4375rem solid transparent;
    border-inline-start: 0.625rem solid currentColor;
    margin-inline-start: 0.125rem;
  }

  .project-room-turn-controls > .project-error {
    margin: 0.375rem 0 0;
    color: var(--color-danger);
    font-size: var(--font-ui-note);
    overflow-wrap: anywhere;
  }

  .project-room-turn-status {
    display: flex;
    align-items: baseline;
    gap: 0.375rem;
    margin: 0.375rem 0 0;
    color: var(--color-text-muted);
    font-size: var(--font-ui-note);
    overflow-wrap: anywhere;
  }

  .project-room-turn-status::before {
    content: "";
    flex: none;
    align-self: center;
    inline-size: 0.375rem;
    block-size: 0.375rem;
    border-radius: 50%;
    background: var(--color-warn);
  }

  .project-room-composer { padding-block: 0.25rem var(--spacing-4); }

  .project-room-width-handle {
    position: absolute;
    z-index: 1;
    inset-block: 0;
    display: grid;
    place-items: center;
    inline-size: 0.75rem;
    color: var(--color-border-strong);
    cursor: col-resize;
    touch-action: none;
    user-select: none;
  }

  .project-room-width-left { inset-inline-start: calc((100% - var(--room-content-width)) / 2 - 1rem); }
  .project-room-width-right { inset-inline-end: calc((100% - var(--room-content-width)) / 2 - 1rem); }
  .project-room-width-handle::before {
    content: "";
    inline-size: 0.1875rem;
    block-size: min(2.25rem, 100%);
    border-radius: 999px;
    background: currentColor;
    visibility: hidden;
  }
  .project-room-width-handle:is(:hover, :focus-visible, [data-dragging])::before { visibility: visible; }
  .project-room-width-handle:focus-visible { outline: 2px solid var(--color-selected-line); outline-offset: -2px; }

  @media (width < 75rem) {
    :scope { --room-column-gutter: 0.375rem; }
    .project-room-width-handle { display: none; }
  }

  @media (height < 36rem) {
    .project-room-composer { padding-block: 0.25rem; }
  }

  @container project-chat (width <= 36rem) {
    :scope { --room-column-gutter: 0.375rem; }
    .project-room-width-handle { display: none; }
    .project-room-header { min-block-size: 2.625rem; padding: 0 0.5rem; }
    .project-room-header-main {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      align-items: center;
      gap: var(--spacing-2);
    }
    .project-room-header p.project-room-meta { margin: 0; }
    .project-room-header p:not(.project-room-meta) { grid-column: 1 / -1; }
    .project-room-header > button { min-block-size: 2.5rem; }
    .project-room-composer { padding-block: 0.25rem 0.5rem; }
  }

  @container project-chat (height < 32rem) {
    .project-room-composer { max-block-size: 65cqh; overflow-y: auto; }
  }
  @container project-chat (height < 18rem) {
    .project-room-empty::before { display: none; }
    .project-room-column { padding-block: var(--spacing-2); }
  }
}
`;
