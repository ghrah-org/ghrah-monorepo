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
`;
