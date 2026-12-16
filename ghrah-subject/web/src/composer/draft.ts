import type { ObserverHost } from "@ghrah/observer-web/host";

// 桌面草稿随内容存活。普通页面继续使用原来的会话键，保留刷新恢复能力。
const drafts = new WeakMap<ObserverHost, Map<string, string>>();

export function readDraft(host: ObserverHost, key: string) {
  return host.contentId ? drafts.get(host)?.get(key) ?? null : sessionStorage.getItem(key);
}

export function writeDraft(host: ObserverHost, key: string, value: string) {
  if (!host.contentId) return sessionStorage.setItem(key, value);
  const values = drafts.get(host) ?? new Map<string, string>();
  values.set(key, value);
  drafts.set(host, values);
}

export interface Attempt {
  readonly id: string;
  readonly text: string;
}

export interface Draft {
  readonly text: string;
  readonly attempt: Attempt | null;
}

function isRecord(input: unknown): input is Record<string, unknown> {
  return typeof input === "object" && input !== null && !Array.isArray(input);
}

export function decodeDraft(input: unknown): Draft {
  if (!isRecord(input)) return { text: "", attempt: null };
  const { text, attempt } = input;
  return {
    text: typeof text === "string" ? text : "",
    attempt: isRecord(attempt) && typeof attempt.id === "string" && typeof attempt.text === "string"
      ? { id: attempt.id, text: attempt.text }
      : null,
  };
}
