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

export interface ObserverHost {
  request(path: string, method?: "GET" | "POST", options?: ObserverRequestOptions): Promise<unknown>;
}

export interface ObserverRequestError extends Error {
  readonly code?: string;
  readonly effect?: string;
}
