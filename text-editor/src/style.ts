export const styles = `
.obs-editor { display: grid; grid-template-rows: auto minmax(0, 1fr); height: 100%; }
.obs-editor > div { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; padding: 10px 16px; }
.obs-editor strong { flex: 1; min-width: 5em; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-size: 13px; }
.obs-editor span { margin-inline-start: auto; font-size: 12px; }
.obs-editor textarea { min-width: 0; min-height: 0; }
.obs-editor button { border: none; border-radius: 6px; background: var(--ghrah-ui-color-highlight, #5b6ee1); color: white; padding: 6px 10px; cursor: pointer; }
.obs-editor button:disabled { opacity: .55; cursor: default; }
.obs-editor textarea { resize: none; padding: 16px; font: 14px/1.6 monospace; color: inherit; background: var(--ghrah-ui-color-canvas, Canvas); border: 0; }
@container obs-window (width < 760px) {
  .obs-editor textarea { padding-block: 8px; min-height: 0; }
}
`;
