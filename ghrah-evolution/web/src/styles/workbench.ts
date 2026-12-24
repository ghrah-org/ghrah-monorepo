/** 原始 public/evolution-workbench.css：页面私有皮肤与旧工作台组件样式，作用域由 .evolution-page 承担。 */
export const workbenchCss = `/*
 * 自进化工作台的页面皮肤：由 evolution.vue 在运行时以 <link> 注入，不经过 Vite 的 CSS 管线
 * 与 @layer tokens 体系；配色是本页私有 palette（作用域在 .evolution-page 内）。
 * 因此本文件在 scripts/check-style-governance.mjs 的 EXEMPT_FILES 中显式豁免，不参与全局
 * token 治理；新增页面若也要走这套皮肤，请把样式放进本文件，不要再复制到组件里。
 */
.evolution-page {
  height: 100vh;
  overflow: hidden;
  color-scheme: dark;

  & {
    --bg: #080b10;
    --bg-elevated: #0d121a;
    --panel: #111821;
    --panel-2: #151e29;
    --panel-3: #1a2532;
    --border: #243244;
    --border-soft: #1a2635;
    --text: #dce5ee;
    --muted: #8494a7;
    --faint: #536476;
    --accent: #5aa9ff;
    --accent-soft: rgba(90, 169, 255, 0.12);
    --green: #58d3a1;
    --green-soft: rgba(88, 211, 161, 0.12);
    --amber: #f2bd63;
    --amber-soft: rgba(242, 189, 99, 0.12);
    --red: #ff7272;
    --red-soft: rgba(255, 114, 114, 0.12);
    --purple: #b69cff;
    --purple-soft: rgba(182, 156, 255, 0.12);
    --mono: "SFMono-Regular", "Cascadia Code", "JetBrains Mono", Consolas, monospace;
    --sans: "Inter", "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    --shadow: 0 24px 60px rgba(0, 0, 0, 0.36);
  }

  * {
    box-sizing: border-box;
  }
  & {
    height: 100%;
  }
  & {
    margin: 0;
    background:
      radial-gradient(900px 500px at 78% -12%, rgba(48, 103, 173, 0.18), transparent 60%),
      radial-gradient(700px 420px at -8% 108%, rgba(64, 49, 140, 0.16), transparent 62%), var(--bg);
    color: var(--text);
    font-family: var(--sans);
    font-size: 13px;
    overflow: hidden;
  }
  button,
  input,
  select {
    font: inherit;
    color: inherit;
  }
  button {
    cursor: pointer;
  }
  ::selection {
    background: rgba(90, 169, 255, 0.28);
  }
  ::-webkit-scrollbar {
    width: 8px;
    height: 8px;
  }
  ::-webkit-scrollbar-track {
    background: transparent;
  }
  ::-webkit-scrollbar-thumb {
    background: #2b3b4e;
    border-radius: 8px;
  }
  ::-webkit-scrollbar-thumb:hover {
    background: #3b5067;
  }

  .app {
    height: 100%;
    display: flex;
    flex-direction: column;
    min-width: 1080px;
  }

  /* top bar */
  .topbar {
    height: 56px;
    flex: 0 0 56px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 18px;
    border-bottom: 1px solid var(--border-soft);
    background: rgba(8, 11, 16, 0.78);
    backdrop-filter: blur(14px);
    z-index: 10;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 11px;
    letter-spacing: 0.14em;
  }
  .brand-mark {
    width: 26px;
    height: 26px;
    border-radius: 8px;
    background: linear-gradient(145deg, #2d7dd2, #7d5cff);
    box-shadow: 0 0 22px rgba(76, 132, 255, 0.38);
    display: grid;
    place-items: center;
    font-size: 12px;
    font-weight: 800;
    color: #fff;
  }
  .back-link {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    margin-right: 6px;
    color: var(--muted);
    text-decoration: none;
    font-size: 11px;
    padding: 5px 8px;
    border-radius: 6px;
    border: 1px solid transparent;
  }
  .back-link:hover {
    color: var(--text);
    background: var(--panel);
    border-color: var(--border-soft);
  }
  .brand-name {
    font-size: 12px;
    font-weight: 750;
    letter-spacing: 0.18em;
  }
  .brand-sub {
    color: var(--faint);
    font-size: 10px;
    letter-spacing: 0.12em;
    margin-left: 2px;
  }
  .top-actions {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .conn {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    height: 28px;
    padding: 0 10px;
    border: 1px solid var(--border);
    border-radius: 999px;
    color: var(--muted);
    font-size: 11px;
    background: rgba(17, 24, 33, 0.7);
  }
  .conn-dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--amber);
    box-shadow: 0 0 8px var(--amber);
  }
  .conn.live .conn-dot {
    background: var(--green);
    box-shadow: 0 0 8px var(--green);
  }
  .btn {
    height: 30px;
    padding: 0 12px;
    border-radius: 7px;
    border: 1px solid var(--border);
    background: var(--panel);
    color: #cbd8e6;
    font-size: 12px;
    transition: 0.16s ease;
  }
  .btn:hover {
    border-color: #3a5574;
    background: var(--panel-2);
  }
  .btn.primary {
    border-color: rgba(90, 169, 255, 0.5);
    background: linear-gradient(180deg, #2e78c8, #2363aa);
    color: #fff;
    box-shadow: 0 4px 16px rgba(46, 120, 200, 0.24);
  }
  .btn.primary:hover {
    background: linear-gradient(180deg, #3a86d6, #2b6fba);
  }
  .btn.danger {
    border-color: rgba(255, 114, 114, 0.35);
    color: #ffb2b2;
  }
  .btn:disabled {
    opacity: 0.42;
    cursor: not-allowed;
  }
  .btn.icon {
    width: 30px;
    padding: 0;
    display: grid;
    place-items: center;
    font-size: 14px;
  }

  .shell {
    flex: 1;
    min-height: 0;
    display: grid;
    grid-template-columns: 286px minmax(0, 1fr);
  }

  /* sidebar */
  .sidebar {
    min-height: 0;
    border-right: 1px solid var(--border-soft);
    background: linear-gradient(180deg, rgba(13, 18, 26, 0.86), rgba(8, 11, 16, 0.6));
    display: flex;
    flex-direction: column;
  }
  .sidebar-head {
    padding: 16px 16px 10px;
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
  .eyebrow {
    color: var(--muted);
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.16em;
    text-transform: uppercase;
  }
  .count-pill {
    min-width: 20px;
    height: 18px;
    padding: 0 6px;
    border-radius: 6px;
    background: var(--panel-3);
    border: 1px solid var(--border);
    color: var(--muted);
    font: 11px var(--mono);
    display: grid;
    place-items: center;
  }
  .search-wrap {
    padding: 0 12px 10px;
  }
  .search {
    display: flex;
    align-items: center;
    gap: 8px;
    height: 32px;
    padding: 0 10px;
    border-radius: 7px;
    border: 1px solid var(--border-soft);
    background: var(--panel);
    color: var(--faint);
  }
  .search input {
    width: 100%;
    border: 0;
    outline: 0;
    background: transparent;
    color: var(--text);
    font-size: 12px;
  }
  .search input::placeholder {
    color: var(--faint);
  }
  .filters {
    display: flex;
    gap: 4px;
    padding: 0 12px 12px;
    flex-wrap: wrap;
  }
  .filter {
    border: 1px solid transparent;
    background: transparent;
    color: var(--faint);
    font-size: 11px;
    padding: 4px 8px;
    border-radius: 6px;
  }
  .filter:hover {
    color: var(--muted);
    background: var(--panel);
  }
  .filter.active {
    color: var(--accent);
    background: var(--accent-soft);
    border-color: rgba(90, 169, 255, 0.22);
  }
  .task-list {
    flex: 1;
    overflow: auto;
    padding: 0 8px 12px;
  }
  .task-item {
    width: 100%;
    text-align: left;
    border: 1px solid transparent;
    background: transparent;
    border-radius: 8px;
    padding: 10px 10px;
    display: grid;
    grid-template-columns: 8px minmax(0, 1fr) auto;
    gap: 9px;
    align-items: start;
    margin-bottom: 2px;
    transition: 0.14s ease;
  }
  .task-item:hover {
    background: rgba(21, 30, 41, 0.7);
    border-color: var(--border-soft);
  }
  .task-item.selected {
    background: linear-gradient(90deg, rgba(90, 169, 255, 0.11), rgba(21, 30, 41, 0.5));
    border-color: rgba(90, 169, 255, 0.28);
  }
  .status-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    margin-top: 5px;
    background: var(--faint);
  }
  .status-dot.created {
    background: var(--faint);
  }
  .status-dot.ingesting,
  .status-dot.analyzing,
  .status-dot.running {
    background: var(--accent);
    box-shadow: 0 0 7px rgba(90, 169, 255, 0.7);
  }
  .status-dot.rejected,
  .status-dot.failed {
    background: var(--red);
    box-shadow: 0 0 7px rgba(255, 114, 114, 0.6);
  }
  .status-dot.done {
    background: var(--green);
    box-shadow: 0 0 7px rgba(88, 211, 161, 0.6);
  }
  .task-item .id {
    font: 11px var(--mono);
    color: #c5d4e4;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .task-item .meta {
    margin-top: 4px;
    color: var(--faint);
    font-size: 10px;
    display: flex;
    gap: 6px;
    align-items: center;
  }
  .task-item .time {
    font: 10px var(--mono);
    color: var(--faint);
    white-space: nowrap;
  }
  .sidebar-foot {
    border-top: 1px solid var(--border-soft);
    padding: 12px 14px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    color: var(--faint);
    font-size: 10px;
  }
  .runtime-chip {
    display: flex;
    align-items: center;
    gap: 6px;
  }

  /* workspace */
  .workspace {
    min-width: 0;
    min-height: 0;
    overflow: auto;
    padding: 18px 20px 26px;
  }
  .task-head {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 16px;
  }
  .task-title-row {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
  }
  .task-title {
    font-size: 19px;
    font-weight: 680;
    letter-spacing: -0.01em;
  }
  .task-id {
    font: 11px var(--mono);
    color: var(--muted);
  }
  .task-sub {
    margin-top: 6px;
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    color: var(--muted);
    font-size: 11px;
  }
  .task-sub .sep {
    color: var(--faint);
  }
  .head-actions {
    display: flex;
    gap: 8px;
    align-items: center;
    flex: 0 0 auto;
  }

  .chip {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    height: 22px;
    padding: 0 8px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--panel);
    color: var(--muted);
    font-size: 10px;
    white-space: nowrap;
  }
  .chip .dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: currentColor;
  }
  .chip.created {
    color: var(--faint);
  }
  .chip.ingesting,
  .chip.analyzing,
  .chip.running {
    color: var(--accent);
    border-color: rgba(90, 169, 255, 0.28);
    background: var(--accent-soft);
  }
  .chip.rejected,
  .chip.failed {
    color: var(--red);
    border-color: rgba(255, 114, 114, 0.28);
    background: var(--red-soft);
  }
  .chip.done {
    color: var(--green);
    border-color: rgba(88, 211, 161, 0.28);
    background: var(--green-soft);
  }
  .chip.mono {
    font-family: var(--mono);
  }

  /* stage rail */
  .stage-rail {
    margin: 18px 0 16px;
    border: 1px solid var(--border-soft);
    background: linear-gradient(180deg, rgba(17, 24, 33, 0.86), rgba(11, 16, 23, 0.8));
    border-radius: 10px;
    padding: 14px 16px 12px;
    display: flex;
    align-items: flex-start;
    gap: 0;
    overflow: hidden;
  }
  .stage {
    flex: 1;
    min-width: 0;
    position: relative;
    display: flex;
    flex-direction: column;
    align-items: center;
    text-align: center;
  }
  .stage::before {
    content: "";
    position: absolute;
    top: 10px;
    left: 50%;
    right: -50%;
    height: 1px;
    background: var(--border);
    z-index: 0;
  }
  .stage:last-child::before {
    display: none;
  }
  .stage.done::before,
  .stage.active::before {
    background: linear-gradient(90deg, rgba(90, 169, 255, 0.55), var(--border));
  }
  .stage.danger::before {
    background: linear-gradient(90deg, rgba(255, 114, 114, 0.5), var(--border));
  }
  .stage-node {
    position: relative;
    z-index: 1;
    width: 21px;
    height: 21px;
    border-radius: 50%;
    border: 1px solid var(--border);
    background: var(--panel);
    color: var(--faint);
    display: grid;
    place-items: center;
    font: 9px var(--mono);
  }
  .stage.done .stage-node {
    border-color: rgba(88, 211, 161, 0.5);
    color: var(--green);
    background: var(--green-soft);
  }
  .stage.active .stage-node {
    border-color: rgba(90, 169, 255, 0.65);
    color: var(--accent);
    background: var(--accent-soft);
    box-shadow: 0 0 14px rgba(90, 169, 255, 0.18);
  }
  .stage.danger .stage-node {
    border-color: rgba(255, 114, 114, 0.55);
    color: var(--red);
    background: var(--red-soft);
  }
  .stage-label {
    margin-top: 7px;
    color: var(--faint);
    font-size: 10px;
    white-space: nowrap;
  }
  .stage.done .stage-label,
  .stage.active .stage-label {
    color: #b9c8d8;
  }
  .stage.danger .stage-label {
    color: #ffb3b3;
  }
  .stage-note {
    margin-top: 2px;
    color: var(--faint);
    font: 9px var(--mono);
    white-space: nowrap;
  }

  /* content */
  .content-grid {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 318px;
    gap: 14px;
    align-items: start;
  }
  .main-col {
    min-width: 0;
  }
  .tabs {
    display: flex;
    gap: 3px;
    border-bottom: 1px solid var(--border-soft);
    margin-bottom: 12px;
    overflow: auto;
  }
  .tab {
    border: 0;
    background: transparent;
    color: var(--faint);
    padding: 8px 10px 9px;
    font-size: 12px;
    position: relative;
    white-space: nowrap;
  }
  .tab:hover {
    color: var(--muted);
  }
  .tab.active {
    color: var(--text);
  }
  .tab.active::after {
    content: "";
    position: absolute;
    left: 8px;
    right: 8px;
    bottom: -1px;
    height: 2px;
    background: var(--accent);
    border-radius: 2px 2px 0 0;
  }
  .tab .num {
    margin-left: 5px;
    font: 10px var(--mono);
    color: var(--faint);
  }
  .tab-panel {
    display: none;
  }
  .tab-panel.active {
    display: block;
    animation: ghrah-evolution-fadein 0.18s ease;
  }
  @keyframes ghrah-evolution-fadein {
    from {
      opacity: 0;
      transform: translateY(2px);
    }
    to {
      opacity: 1;
      transform: none;
    }
  }

  .card {
    border: 1px solid var(--border-soft);
    border-radius: 10px;
    background: linear-gradient(180deg, rgba(17, 24, 33, 0.9), rgba(12, 17, 24, 0.82));
    margin-bottom: 12px;
    overflow: hidden;
  }
  .card-head {
    padding: 12px 14px;
    border-bottom: 1px solid var(--border-soft);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  .card-title {
    font-size: 12px;
    font-weight: 650;
    letter-spacing: 0.02em;
  }
  .card-sub {
    margin-top: 3px;
    color: var(--faint);
    font-size: 10px;
  }
  .card-body {
    padding: 14px;
  }
  .card-body.tight {
    padding: 10px 14px;
  }

  .metrics {
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 8px;
  }
  .metric {
    border: 1px solid var(--border-soft);
    border-radius: 8px;
    background: rgba(8, 12, 18, 0.45);
    padding: 10px 10px 9px;
    min-width: 0;
  }
  .metric .k {
    color: var(--faint);
    font-size: 9px;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .metric .v {
    margin-top: 5px;
    font: 20px var(--mono);
    color: #e7f0fa;
    line-height: 1;
  }
  .metric .v small {
    font: 10px var(--sans);
    color: var(--faint);
    margin-left: 3px;
  }
  .metric.good .v {
    color: var(--green);
  }
  .metric.warn .v {
    color: var(--amber);
  }
  .metric.bad .v {
    color: var(--red);
  }

  .split {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 12px;
  }
  .kv {
    display: grid;
    grid-template-columns: 110px minmax(0, 1fr);
    gap: 8px;
    padding: 5px 0;
  }
  .kv .k {
    color: var(--faint);
    font-size: 10px;
  }
  .kv .v {
    color: #cbd8e6;
    font: 11px var(--mono);
    overflow-wrap: anywhere;
  }
  .mono {
    font-family: var(--mono);
  }
  .muted {
    color: var(--muted);
  }
  .faint {
    color: var(--faint);
  }

  .callout {
    border: 1px solid rgba(255, 114, 114, 0.26);
    border-left: 2px solid var(--red);
    background: linear-gradient(90deg, rgba(255, 114, 114, 0.08), rgba(255, 114, 114, 0.02));
    border-radius: 7px;
    padding: 11px 12px;
    display: flex;
    gap: 10px;
    align-items: flex-start;
  }
  .callout.warn {
    border-color: rgba(242, 189, 99, 0.26);
    border-left-color: var(--amber);
    background: rgba(242, 189, 99, 0.06);
  }
  .callout .co-icon {
    font-size: 14px;
    line-height: 1;
    margin-top: 1px;
  }
  .callout .co-title {
    font-size: 11px;
    font-weight: 650;
    color: #ffd0d0;
  }
  .callout.warn .co-title {
    color: #ffe2ad;
  }
  .callout .co-text {
    margin-top: 4px;
    color: var(--muted);
    font-size: 11px;
    line-height: 1.55;
  }

  table.grid {
    width: 100%;
    border-collapse: collapse;
    font-size: 11px;
  }
  table.grid th {
    text-align: left;
    color: var(--faint);
    font-weight: 600;
    font-size: 9px;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    padding: 7px 8px;
    border-bottom: 1px solid var(--border-soft);
    white-space: nowrap;
  }
  table.grid td {
    padding: 8px;
    border-bottom: 1px solid rgba(26, 38, 53, 0.6);
    vertical-align: top;
  }
  table.grid tr:last-child td {
    border-bottom: 0;
  }
  table.grid tr:hover td {
    background: rgba(21, 30, 41, 0.4);
  }
  .mono-sm {
    font: 10px var(--mono);
    color: #b9c8d8;
  }
  .goal-cell {
    max-width: 420px;
    color: #c9d6e4;
    line-height: 1.5;
  }
  .badge {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    height: 19px;
    padding: 0 7px;
    border-radius: 5px;
    border: 1px solid var(--border);
    background: var(--panel);
    color: var(--muted);
    font-size: 9px;
    white-space: nowrap;
  }
  .badge.green {
    color: var(--green);
    border-color: rgba(88, 211, 161, 0.28);
    background: var(--green-soft);
  }
  .badge.blue {
    color: var(--accent);
    border-color: rgba(90, 169, 255, 0.28);
    background: var(--accent-soft);
  }
  .badge.amber {
    color: var(--amber);
    border-color: rgba(242, 189, 99, 0.28);
    background: var(--amber-soft);
  }
  .badge.red {
    color: var(--red);
    border-color: rgba(255, 114, 114, 0.28);
    background: var(--red-soft);
  }
  .badge.purple {
    color: var(--purple);
    border-color: rgba(182, 156, 255, 0.28);
    background: var(--purple-soft);
  }
  .badge.muted {
    color: var(--faint);
  }

  .empty {
    padding: 26px 18px;
    text-align: center;
    color: var(--faint);
    border: 1px dashed var(--border);
    border-radius: 8px;
    background: rgba(8, 12, 18, 0.32);
  }
  .empty .empty-icon {
    font-size: 22px;
    opacity: 0.55;
  }
  .empty .empty-title {
    margin-top: 8px;
    color: var(--muted);
    font-size: 12px;
  }
  .empty .empty-text {
    margin-top: 4px;
    font-size: 11px;
    line-height: 1.6;
  }

  /* inspector */
  .inspector {
    position: sticky;
    top: 0;
    min-width: 0;
  }
  .run-card {
    border: 1px solid rgba(90, 169, 255, 0.18);
    border-radius: 10px;
    background: linear-gradient(160deg, rgba(24, 45, 68, 0.72), rgba(12, 18, 26, 0.9));
    padding: 14px;
    margin-bottom: 12px;
  }
  .run-label {
    color: var(--faint);
    font-size: 9px;
    letter-spacing: 0.12em;
    text-transform: uppercase;
  }
  .run-model {
    margin-top: 6px;
    font: 11px var(--mono);
    color: #d6e5f5;
    overflow-wrap: anywhere;
  }
  .run-state {
    margin-top: 10px;
    display: flex;
    align-items: center;
    gap: 8px;
    color: var(--muted);
    font-size: 11px;
  }
  .run-state .pulse {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--faint);
  }
  .run-state.running .pulse {
    background: var(--accent);
    box-shadow: 0 0 10px var(--accent);
    animation: ghrah-evolution-pulse 1.4s infinite;
  }
  @keyframes ghrah-evolution-pulse {
    0%,
    100% {
      opacity: 1;
    }
    50% {
      opacity: 0.35;
    }
  }
  .run-actions {
    display: flex;
    gap: 8px;
    margin-top: 12px;
  }
  .run-actions .btn {
    flex: 1;
  }
  .run-hint {
    margin-top: 9px;
    color: var(--faint);
    font-size: 10px;
    line-height: 1.5;
  }

  .log {
    max-height: 210px;
    overflow: auto;
    padding: 2px 0;
  }
  .log-row {
    display: grid;
    grid-template-columns: 54px 10px minmax(0, 1fr);
    gap: 8px;
    padding: 5px 0;
    align-items: start;
  }
  .log-time {
    font: 9px var(--mono);
    color: var(--faint);
    padding-top: 1px;
  }
  .log-dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--border);
    margin-top: 4px;
  }
  .log-row.ok .log-dot {
    background: var(--green);
  }
  .log-row.warn .log-dot {
    background: var(--amber);
  }
  .log-row.err .log-dot {
    background: var(--red);
  }
  .log-text {
    color: var(--muted);
    font-size: 10px;
    line-height: 1.5;
  }
  .log-text b {
    color: #cddceb;
    font-weight: 600;
  }

  .artifact-list {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .artifact {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 7px 8px;
    border-radius: 6px;
    color: var(--muted);
    font-size: 10px;
  }
  .artifact:hover {
    background: var(--panel-2);
    color: #cbd8e6;
  }
  .artifact .file {
    display: flex;
    align-items: center;
    gap: 7px;
    min-width: 0;
  }
  .artifact .file span {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-family: var(--mono);
  }
  .artifact .size {
    color: var(--faint);
    font: 9px var(--mono);
  }

  /* modal */
  .overlay {
    position: fixed;
    inset: 0;
    z-index: 50;
    display: none;
    background: rgba(3, 6, 10, 0.68);
    backdrop-filter: blur(5px);
    align-items: center;
    justify-content: center;
    padding: 20px;
  }
  .overlay.open {
    display: flex;
    animation: ghrah-evolution-fadein 0.16s ease;
  }
  .modal {
    width: min(620px, 94vw);
    border: 1px solid var(--border);
    border-radius: 12px;
    background: #0f1620;
    box-shadow: var(--shadow);
    overflow: hidden;
  }
  .modal-head {
    padding: 16px 18px 12px;
    border-bottom: 1px solid var(--border-soft);
    display: flex;
    justify-content: space-between;
    gap: 12px;
  }
  .modal.wide {
    width: min(1040px, 96vw);
  }
  .catalog-grid {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 300px;
    gap: 14px;
  }
  .catalog-panel {
    border: 1px solid var(--border-soft);
    border-radius: 9px;
    background: rgba(8, 12, 18, 0.35);
    overflow: hidden;
  }
  .catalog-head {
    padding: 10px 12px;
    border-bottom: 1px solid var(--border-soft);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .catalog-title {
    color: #cbd8e6;
    font-size: 11px;
    font-weight: 650;
  }
  .catalog-count {
    color: var(--faint);
    font: 9px var(--mono);
  }
  .catalog-tools {
    padding: 8px 10px;
    border-bottom: 1px solid var(--border-soft);
    display: flex;
    gap: 8px;
  }
  .catalog-tools .search {
    flex: 1;
    height: 28px;
  }
  .catalog-tools .search input {
    font-size: 10px;
  }
  .catalog-list {
    max-height: 360px;
    overflow: auto;
    padding: 4px 6px 8px;
  }
  .catalog-group {
    padding: 7px 6px 3px;
    color: var(--faint);
    font: 9px var(--mono);
  }
  .trajectory-row {
    display: grid;
    grid-template-columns: 16px minmax(0, 1fr) auto;
    gap: 8px;
    padding: 8px 7px;
    border-radius: 7px;
    cursor: pointer;
    align-items: start;
  }
  .trajectory-row:hover {
    background: rgba(21, 30, 41, 0.65);
  }
  .trajectory-row.checked {
    background: rgba(90, 169, 255, 0.09);
  }
  .trajectory-row input {
    margin-top: 2px;
    accent-color: var(--accent);
  }
  .trajectory-title {
    color: #cbd8e6;
    font-size: 11px;
    line-height: 1.4;
    overflow: hidden;
    text-overflow: ellipsis;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
  }
  .trajectory-meta {
    margin-top: 3px;
    color: var(--faint);
    font: 9px var(--mono);
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
  }
  .trajectory-time {
    color: var(--faint);
    font: 9px var(--mono);
    white-space: nowrap;
  }
  .ability-list {
    padding: 6px;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .ability-option {
    display: grid;
    grid-template-columns: 14px minmax(0, 1fr);
    gap: 8px;
    padding: 9px 8px;
    border: 1px solid transparent;
    border-radius: 7px;
    cursor: pointer;
  }
  .ability-option:hover {
    background: rgba(21, 30, 41, 0.65);
  }
  .ability-option.checked {
    border-color: rgba(90, 169, 255, 0.35);
    background: rgba(90, 169, 255, 0.09);
  }
  .ability-option input {
    margin-top: 2px;
    accent-color: var(--accent);
  }
  .ability-name {
    color: #d5e2f0;
    font: 10px var(--mono);
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .ability-title {
    color: var(--muted);
    font-size: 10px;
    margin-top: 3px;
  }
  .ability-meta {
    color: var(--faint);
    font: 9px var(--mono);
    margin-top: 3px;
  }
  .selection-bar {
    margin-top: 12px;
    padding: 10px 12px;
    border: 1px solid var(--border-soft);
    border-radius: 8px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    background: rgba(8, 12, 18, 0.35);
    color: var(--muted);
    font-size: 10px;
  }
  .selection-bar b {
    color: var(--accent);
    font: 11px var(--mono);
  }
  .catalog-empty {
    padding: 26px 12px;
    text-align: center;
    color: var(--faint);
    font-size: 10px;
    line-height: 1.6;
  }
  .modal-title {
    font-size: 14px;
    font-weight: 650;
  }
  .modal-sub {
    margin-top: 3px;
    color: var(--faint);
    font-size: 10px;
    line-height: 1.5;
  }
  .modal-body {
    padding: 16px 18px;
    display: grid;
    gap: 12px;
  }
  .field label {
    display: block;
    color: var(--muted);
    font-size: 10px;
    margin-bottom: 5px;
  }
  .field input,
  .field select {
    width: 100%;
    height: 34px;
    border-radius: 7px;
    border: 1px solid var(--border);
    background: #0b1118;
    color: var(--text);
    padding: 0 10px;
    outline: 0;
    font-size: 11px;
    appearance: none;
    -webkit-appearance: none;
  }
  .field input:focus,
  .field select:focus {
    border-color: rgba(90, 169, 255, 0.55);
    box-shadow: 0 0 0 3px rgba(90, 169, 255, 0.08);
  }
  .field .hint {
    margin-top: 4px;
    color: var(--faint);
    font-size: 9px;
    line-height: 1.4;
  }
  .field.two {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
  }
  .modal-foot {
    padding: 12px 18px;
    border-top: 1px solid var(--border-soft);
    display: flex;
    justify-content: flex-end;
    gap: 8px;
  }
  .form-error {
    display: none;
    color: #ffb2b2;
    font-size: 10px;
  }
  .form-error.show {
    display: block;
  }

  /* toast */
  .toast-wrap {
    position: fixed;
    right: 18px;
    bottom: 18px;
    z-index: 80;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .toast {
    min-width: 240px;
    max-width: 360px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: #121b25;
    box-shadow: var(--shadow);
    padding: 10px 12px;
    color: #cbd8e6;
    font-size: 11px;
    animation: ghrah-evolution-toast-in 0.2s ease;
  }
  .toast.err {
    border-color: rgba(255, 114, 114, 0.3);
  }
  .toast.ok {
    border-color: rgba(88, 211, 161, 0.3);
  }
  @keyframes ghrah-evolution-toast-in {
    from {
      opacity: 0;
      transform: translateY(6px);
    }
    to {
      opacity: 1;
      transform: none;
    }
  }

  .hidden {
    display: none !important;
  }
  .mob-only {
    display: none;
  }
  @media (max-width: 1280px) {
    .app {
      min-width: 0;
    }
    .content-grid {
      grid-template-columns: minmax(0, 1fr) 288px;
    }
    .metrics {
      grid-template-columns: repeat(3, minmax(0, 1fr));
    }
  }
  @media (max-width: 1080px) {
    .shell {
      grid-template-columns: 240px minmax(0, 1fr);
    }
    .content-grid {
      grid-template-columns: 1fr;
    }
    .inspector {
      position: static;
      order: -1;
    }
    .split {
      grid-template-columns: 1fr;
    }
  }
  @media (max-width: 820px) {
    body {
      overflow: auto;
    }
    .app {
      min-width: 0;
    }
    .shell {
      display: block;
    }
    .sidebar {
      border-right: 0;
      border-bottom: 1px solid var(--border-soft);
    }
    .task-list {
      max-height: 230px;
    }
    .workspace {
      padding: 14px;
    }
    .task-head {
      flex-direction: column;
    }
    .head-actions {
      width: 100%;
      justify-content: flex-end;
    }
    .stage-rail {
      overflow-x: auto;
    }
    .stage {
      min-width: 92px;
    }
    .metrics {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .topbar {
      padding: 0 12px;
    }
    .brand-sub {
      display: none;
    }
  }
}
`;
