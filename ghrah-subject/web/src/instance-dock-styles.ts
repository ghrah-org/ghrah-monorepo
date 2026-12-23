export const instanceDockStyles = `
.subject-project { --project-dock-width: 4.75rem; }
.subject-project[data-instance-dock] {
  grid-template-columns: var(--project-rail-width) var(--project-nav-width) minmax(0, 1fr) var(--project-dock-width);
}
.subject-project .instance-dock {
  grid-area: 1 / 4 / 3 / 5;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.625rem;
  min-block-size: 0;
  min-inline-size: 0;
  padding: 0.75rem 0.375rem;
  overflow: hidden auto;
  border-inline-start: var(--project-border-width) solid var(--project-border);
  background: var(--project-chrome);
  box-sizing: border-box;
}
.subject-project .instance-dock-entry {
  appearance: none;
  display: flex;
  flex: none;
  flex-direction: column;
  align-items: center;
  gap: 0.375rem;
  inline-size: 100%;
  padding: 0.25rem 0.125rem;
  border: 0;
  border-radius: 0.75rem;
  background: transparent;
  color: var(--project-muted);
  cursor: pointer;
  font: inherit;
  font-size: var(--project-font-size-caption);
  font-weight: 650;
  line-height: 1.25;
  touch-action: manipulation;
}
.subject-project .instance-dock-entry:hover { color: var(--project-text); }
.subject-project .instance-dock-icon {
  display: grid;
  inline-size: 2.625rem;
  block-size: 2.625rem;
  place-items: center;
  border: var(--project-border-width) solid var(--project-border);
  border-radius: 0.875rem;
  background: var(--project-surface);
  color: var(--project-highlight);
  transition: transform 140ms ease, background 140ms ease, border-color 140ms ease, box-shadow 140ms ease;
}
.subject-project .instance-dock-icon > svg { inline-size: 1.25rem; block-size: 1.25rem; }
.subject-project .instance-dock-entry:hover .instance-dock-icon {
  border-color: color-mix(in srgb, var(--project-highlight) 45%, var(--project-border));
  background: color-mix(in srgb, var(--project-highlight) 11%, var(--project-surface));
  transform: translateY(-1px);
}
.subject-project .instance-dock-entry[aria-pressed=true] { color: var(--project-text); }
.subject-project .instance-dock-entry[aria-pressed=true] .instance-dock-icon {
  border-color: var(--project-highlight);
  background: linear-gradient(135deg, var(--project-highlight), color-mix(in srgb, var(--project-highlight) 72%, #9aa8ff));
  color: var(--project-on-highlight);
  box-shadow: 0 0.5rem 1.25rem color-mix(in srgb, var(--project-highlight) 32%, transparent),
    inset 0 1px 0 rgb(255 255 255 / 24%);
  transform: translateY(-1px);
}
.subject-project .instance-dock-entry:focus-visible {
  outline: 2px solid var(--project-focus);
  outline-offset: 2px;
}
.subject-project[data-capability-active] {
  grid-template-columns: var(--project-rail-width) minmax(0, 1fr);
}
.subject-project[data-capability-active][data-instance-dock] {
  grid-template-columns: var(--project-rail-width) minmax(0, 1fr) var(--project-dock-width);
}
.subject-project[data-capability-active] .project-navigation { display: none; }
.subject-project[data-capability-active] .project-workspace { grid-area: 1 / 2 / 3 / 3; }
.subject-project[data-capability-active][data-instance-dock] .instance-dock { grid-area: 1 / 3 / 3 / 4; }
.subject-project[data-capability-active] .project-profile { grid-area: 2 / 1 / 3 / 2; }
.subject-project .project-capability {
  grid-area: 1 / 1 / -1 / 1;
  display: flex;
  flex-direction: column;
  min-block-size: 0;
  min-inline-size: 0;
  overflow: hidden;
}
.subject-project .project-capability > * {
  flex: 1 1 auto;
  min-block-size: 0;
  min-inline-size: 0;
}
.subject-project .project-workspace[data-capability-active] > :not(.project-capability) { display: none; }

@media (width > 48rem) {
  .subject-project[data-capability-active] .project-rail {
    grid-area: 1 / 1 / 3 / 2;
    padding-block-end: 5rem;
  }
  .subject-project[data-capability-active] .project-profile .instance-profile-control {
    flex-direction: column;
    gap: 0;
    padding: 0.5rem 0;
    border-top: 0;
    border-right: 0;
    background: var(--project-chrome);
  }
  .subject-project[data-capability-active] .project-profile .instance-avatar-button {
    inline-size: 100%;
    flex: 0 0 auto;
  }
  .subject-project[data-capability-active] .project-profile :where(.instance-profile-copy, .instance-menu-trigger) { display: none; }
}

@media (width <= 48rem) {
  .subject-project[data-instance-dock] {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto auto minmax(0, 1fr) auto auto;
  }
  .subject-project[data-instance-dock] .project-profile { grid-area: 5 / 1; }
  .subject-project .instance-dock {
    grid-area: 4 / 1;
    flex-direction: row;
    align-items: center;
    gap: 0.5rem;
    padding: 0.375rem 0.5rem;
    overflow: auto hidden;
    border-inline-start: 0;
    border-block-start: var(--project-border-width) solid var(--project-border);
  }
  .subject-project .instance-dock-entry {
    flex: none;
    flex-direction: row;
    gap: 0.375rem;
    inline-size: auto;
    padding: 0.25rem 0.5rem;
  }
  .subject-project .instance-dock-icon { inline-size: 2.25rem; block-size: 2.25rem; border-radius: 0.75rem; }
  .subject-project[data-capability-active] {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto auto minmax(0, 1fr) auto;
  }
  .subject-project[data-capability-active] .project-rail { grid-area: 1 / 1; }
  .subject-project[data-capability-active] .project-workspace { grid-area: 3 / 1; }
  .subject-project[data-capability-active] .project-profile { grid-area: 4 / 1; }
  .subject-project[data-capability-active][data-instance-dock] {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto auto minmax(0, 1fr) auto auto;
  }
  .subject-project[data-capability-active] .instance-dock { grid-area: 4 / 1; }
  .subject-project[data-capability-active][data-instance-dock] .project-profile { grid-area: 5 / 1; }
}
`;
