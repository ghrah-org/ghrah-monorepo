export const actionChainCanvasStyles = `
.agent-chain .ac-canvas {
  contain: inline-size; min-inline-size: 0; border: var(--project-border-width) solid var(--project-border); border-radius: var(--project-radius-md);
  background: var(--project-canvas);
}
.agent-chain .ac-legend {
  display: flex; flex-wrap: wrap;
  gap: var(--ghrah-ui-space-text-2, 0.25em) var(--ghrah-ui-space-text-6, 0.75em);
  padding: var(--ghrah-ui-space-text-4, 0.5em) var(--ghrah-ui-space-text-6, 0.75em);
  border-block-end: var(--project-border-width) solid var(--project-border); color: var(--project-muted); font-size: var(--project-font-size-caption);
}
.agent-chain .ac-legend-item { display: inline-flex; align-items: center; gap: var(--ghrah-ui-space-text-3, 0.375em); }
.agent-chain .ac-legend-item i { inline-size: 0.625rem; block-size: 0.625rem; border-radius: 50%; background: var(--ac-tint); }
.agent-chain .ac-kind-model { --ac-tint: light-dark(#5753ae, #a39df0); }
.agent-chain .ac-kind-tool { --ac-tint: light-dark(#8b591d, #e7b468); }
.agent-chain .ac-kind-turn { --ac-tint: light-dark(#2c765a, #78c8a7); }
.agent-chain .ac-kind-problem { --ac-tint: var(--project-danger); }
.agent-chain .ac-canvas-viewport { overflow: auto; overscroll-behavior-inline: contain; max-block-size: 18rem; }
.agent-chain .ac-canvas-svg { display: block; max-inline-size: none; user-select: none; }
.agent-chain .ac-edge { fill: none; stroke: var(--project-border-strong); stroke-width: 1.5; }
.agent-chain .ac-edge--dashed { stroke-dasharray: 6 3; }
.agent-chain .ac-node { cursor: pointer; }
.agent-chain .ac-node-box { fill: var(--project-surface); stroke: var(--project-border-strong); }
.agent-chain .ac-node[aria-pressed="true"] .ac-node-box,
.agent-chain .ac-node:focus-visible .ac-node-box { stroke: var(--project-focus); stroke-width: 2; }
.agent-chain .ac-node-tint { fill: var(--ac-tint); }
.agent-chain .ac-node-time { fill: var(--project-text); font-size: var(--project-font-size-caption); font-variant-numeric: tabular-nums; }
.agent-chain .ac-node-caption { fill: var(--project-muted); font-size: var(--project-font-size-caption); }
.agent-chain .ac-kind-problem .ac-node-caption { fill: var(--project-danger); }
.agent-chain .ac-head-badge {
  fill: light-dark(#2c765a, #78c8a7); font-size: var(--project-font-size-caption); font-weight: 700; text-anchor: end;
}

.agent-chain .ac-toolbar, .agent-chain .ac-inspector header {
  display: flex; align-items: center; flex-wrap: wrap; gap: .75rem;
}
.agent-chain .ac-toolbar h4, .agent-chain .ac-inspector header h5 { margin: 0; }
.agent-chain .ac-toolbar > button:last-child { margin-inline-start: auto; }
.agent-chain .ac-branch-toolbar {
  padding: .65rem .75rem; border-block: 1px solid var(--project-border);
  background: var(--project-canvas); border-radius: var(--project-radius-md);
}
.agent-chain .ac-muted, .ac-muted { color: var(--project-muted); font-size: var(--project-font-size-caption); }
.agent-chain .ac-control-turn { margin: 0; padding: 0; list-style: none; }
.agent-chain .ac-control-turn li { display: flex; align-items: center; gap: .5rem; }
.agent-chain .ac-branch-menu summary, .agent-chain .ac-visible summary { cursor: pointer; }
.agent-chain .ac-branch-menu button { margin: .5rem .35rem 0 0; }
.agent-chain .ac-visible { margin-block: .6rem; }
.agent-chain .ac-visible fieldset {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(min(16rem, 100%), 1fr)); gap: .4rem;
  border: 1px solid var(--project-border); border-radius: var(--project-radius-md); padding: .6rem;
}
.agent-chain .ac-visible fieldset label { display: flex; flex-wrap: wrap; gap: .4rem; align-items: center; }
.agent-chain .ac-lanes {
  display: flex; flex-wrap: wrap; gap: .35rem .8rem; list-style: none; margin: 0; padding: .5rem .75rem;
  border-block-end: 1px solid var(--project-border);
}
.agent-chain .ac-lanes li { display: flex; align-items: baseline; gap: .3rem; }
.agent-chain .ac-lane-index { color: var(--project-muted); font-variant-numeric: tabular-nums; }
.agent-chain .ac-fork-label { fill: var(--project-muted); font-size: 11px; font-weight: 700; }
.agent-chain .ac-legend > button { margin-inline-start: auto; }
.agent-chain .ac-lane-rule { stroke: var(--project-border); stroke-dasharray: 3 6; }
.agent-chain .ac-timeline { margin-block: .75rem; }
.agent-chain .ac-timeline ol { display: grid; gap: .35rem; list-style: none; padding: 0; }
.agent-chain .ac-timeline li > button {
  display: flex; width: 100%; flex-wrap: wrap; align-items: baseline; gap: .3rem .75rem; text-align: start;
}
.agent-chain .ac-timeline li > button[aria-pressed="true"] { outline: 2px solid var(--project-focus); }
.agent-chain .ac-inspector, .agent-chain .agent-chain-detail {
  margin-block: .75rem; padding: .8rem; border: 1px solid var(--project-border);
  border-radius: var(--project-radius-md); background: var(--project-surface);
}
.agent-chain .ac-turn-dialogue {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(min(18rem, 100%), 1fr)); gap: .65rem;
}
.agent-chain .ac-turn-dialogue article {
  background: var(--project-canvas); border-radius: var(--project-radius-md); padding: .6rem; min-inline-size: 0;
}
.agent-chain .ac-turn-dialogue h6, .agent-chain .ac-failure h6 { font-size: inherit; margin: 0; }
.agent-chain .ac-turn-steps ol { margin-block-end: 0; padding-inline-start: 1.5rem; }
.agent-chain .ac-turn-steps li { padding: .3rem 0; overflow-wrap: anywhere; }
.agent-chain .ac-turn-steps time { margin-inline: .5rem; color: var(--project-muted); }
.agent-chain .ac-step-error { color: var(--project-danger); }
.agent-chain .ac-failure {
  background: var(--project-canvas); border-inline-start: 3px solid var(--project-danger);
  padding: .75rem; margin-block: .5rem;
}
.agent-chain .ac-failure pre { white-space: pre-wrap; overflow-wrap: anywhere; margin: .5rem 0; }
.agent-chain .ac-budget p { margin-block: .25rem; }
.agent-chain .ac-budget-track { position: relative; max-inline-size: 34rem; }
.agent-chain .ac-budget meter { inline-size: 100%; block-size: .8rem; display: block; margin-block: .4rem; }
.agent-chain .ac-budget-threshold {
  position: absolute; inset-block: 0; border-inline-start: 2px solid var(--project-text);
}
`;
