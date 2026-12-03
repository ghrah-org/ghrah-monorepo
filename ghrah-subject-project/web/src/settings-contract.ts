export type SettingsRoute = "agent-templates" | "ability" | "connections";

export interface InstanceSettingsScope {
  readonly open: boolean;
  readonly route: SettingsRoute | null;
  close(): void;
  setAvailable(routes: readonly SettingsRoute[]): void;
}
