import type { Component } from "vue";

/** Observer 向动态构件提供的范围有限的浏览器宿主接口。 */
export type ObserverJson =
  | null
  | boolean
  | number
  | string
  | readonly ObserverJson[]
  | { readonly [key: string]: ObserverJson };

export interface ObserverRequestOptions {
  readonly body?: ObserverJson;
  readonly signal?: AbortSignal;
}

export interface ObserverUiContribution {
  readonly point: string;
  readonly id: string;
  readonly label: string;
  readonly order: number;
  readonly owner: string;
  readonly module: string;
  readonly icon: Component;
  readonly view: Component;
}

export interface ObserverUi {
  readonly contributions: readonly ObserverUiContribution[];
  subscribe(listener: (contributions: readonly ObserverUiContribution[]) => void): () => void;
}

export interface ObserverHost {
  request(path: string, method?: "GET" | "POST", options?: ObserverRequestOptions): Promise<unknown>;
  upload(path: string, file: File, options?: ObserverUploadOptions): Promise<unknown>;
  readonly connection: ObserverConnection;
  readonly ui: ObserverUi;
}

export interface ObserverUploadOptions {
  readonly signal?: AbortSignal;
  readonly onProgress?: (ratio: number) => void;
}

export type ObserverConnectionState = "connecting" | "connected" | "reconnecting" | "disconnected" | "invalid";

export interface ObserverConnection {
  readonly url: string;
  subscribe(listener: (state: ObserverConnectionState) => void): () => void;
  connect(): void;
  disconnect(): void;
}

export interface ObserverRequestError extends Error {
  readonly code?: string;
  readonly effect?: string;
}

/** 设置页通过父插槽报告影响切页和关闭的状态。 */
export interface ObserverSettingsPageScope {
  setDirty(dirty: boolean): void;
  setPending(pending: boolean): void;
}
