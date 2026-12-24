// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** Original quality stepper scoped CSS, scoped under .ghrah-quality-root. */
export const stepperCss = `.ghrah-quality-root .quality-stepper {
  display: flex;
  padding-top: var(--quality-spacing-2);
}

.ghrah-quality-root .quality-step {
  position: relative;
  flex: 1;
  min-width: 0;
  text-align: center;
}

.ghrah-quality-root .quality-step::after {
  content: "";
  position: absolute;
  top: 0.7rem;
  left: calc(50% + 0.9rem);
  right: calc(-50% + 0.9rem);
  height: 1px;
  background: var(--quality-color-border);
}

.ghrah-quality-root .quality-step:last-child::after {
  display: none;
}

.ghrah-quality-root .quality-step-node {
  position: relative;
  z-index: 1;
  display: grid;
  place-items: center;
  width: 1.4rem;
  height: 1.4rem;
  margin: 0 auto;
  border: 1px solid var(--quality-color-border-strong);
  border-radius: 50%;
  background: var(--quality-color-surface);
  color: var(--quality-color-text-subtle);
  font-family: var(--quality-font-ui-code);
  font-size: var(--quality-font-ui-eyebrow);
}

.ghrah-quality-root .quality-step-label {
  display: block;
  margin-top: var(--quality-spacing-2);
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-step-note {
  display: block;
  margin-top: 0.125rem;
  color: var(--quality-color-text-subtle);
  font-family: var(--quality-font-ui-code);
  font-size: var(--quality-font-ui-eyebrow);
  overflow-wrap: anywhere;
}

.ghrah-quality-root .quality-step.is-done .quality-step-node {
  border-color: var(--quality-color-success);
  color: var(--quality-color-success);
}

.ghrah-quality-root .quality-step.is-done::after {
  background: var(--quality-color-success);
}

.ghrah-quality-root .quality-step.is-active .quality-step-node {
  border-color: var(--quality-color-action);
  color: var(--quality-color-action);
  animation: quality-pulse 1.8s ease-in-out infinite;
}

.ghrah-quality-root .quality-step.is-waiting .quality-step-node {
  border-color: var(--quality-color-warn);
  color: var(--quality-color-warn);
}

.ghrah-quality-root .quality-step.is-failed .quality-step-node {
  border-color: var(--quality-color-danger);
  color: var(--quality-color-danger);
}

.ghrah-quality-root .quality-step.is-failed .quality-step-label {
  color: var(--quality-color-danger);
}

.ghrah-quality-root .quality-step.is-interrupted .quality-step-node {
  border-color: var(--quality-color-warn);
  color: var(--quality-color-warn);
}

.ghrah-quality-root .quality-step-current {
  display: flex;
  gap: var(--quality-spacing-3);
  align-items: baseline;
  margin: var(--quality-spacing-3) 0 0;
  color: var(--quality-color-text-muted);
  font-size: var(--quality-font-ui-note);
}

.ghrah-quality-root .quality-step-count {
  margin-left: auto;
  font-family: var(--quality-font-ui-code);
  font-size: var(--quality-font-ui-eyebrow);
  color: var(--quality-color-text-subtle);
}

@keyframes quality-pulse {
  0%,
  100% {
    box-shadow: 0 0 0 0 rgb(27 26 23 / 18%);
  }
  50% {
    box-shadow: 0 0 0 0.25rem rgb(27 26 23 / 6%);
  }
}

`;
