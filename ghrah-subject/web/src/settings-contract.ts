import type { AppearanceScope } from "./appearance.ts";

export type SettingsRoute = "agent-templates" | "ability" | "connections" | "storage" | "appearance";

export interface InstanceScope {
  readonly target: HTMLElement | null;
  readonly settingsTarget?: HTMLElement | null;
  readonly appearance?: AppearanceScope;
}

export interface InstanceSettingsScope {
  readonly open: boolean;
  readonly route: SettingsRoute | null;
  readonly target?: HTMLElement | null;
  readonly appearance?: AppearanceScope;
  close(): void;
  setAvailable(routes: readonly SettingsRoute[]): void;
}
