/** 构建时的宿主接口版本，不代表本次挂载已获得可选能力。 */
export type ObserverHostVersion = 1;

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

/** 当前内容主动提供的本地接收端，只能追加用户选中的文本。 */
export interface ObserverOffer {
  readonly title: string;
  appendQuote(text: string): boolean;
}

export interface ObserverHost {
  /** 由桌面按当前挂载提供，组件卸载时须撤回本次接收端。 */
  readonly borrowed?: boolean;
  offer?(value: ObserverOffer): () => void;
  /** 同一内容及其子树共享一个宿主。移动、保管与恢复不换宿主，普通页面无桌面内容标识。 */
  readonly contentId?: string;
  /** 当前内容的所在窗口是否接纳了一份外借 Room。 */
  readonly hosting?: boolean;
  /** 将宿主窗口内的当前选区交给所接纳的 Room 草稿。 */
  quote?(text: string): boolean;
  request(path: string, method?: "GET" | "POST", options?: ObserverRequestOptions): Promise<unknown>;
  upload(path: string, file: File, options?: ObserverUploadOptions): Promise<unknown>;
  readonly connection: ObserverConnection;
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
  readonly status?: number;
  readonly kind?: "http" | "transport" | "decode" | "aborted" | "validation";
  readonly stage?: "begin" | "append" | "finish";
  readonly code?: string;
  readonly effect?: string;
}

/** 设置页通过父插槽报告影响切页和关闭的状态。 */
export interface ObserverSettingsPageScope {
  setDirty(dirty: boolean): void;
  setPending(pending: boolean): void;
}
