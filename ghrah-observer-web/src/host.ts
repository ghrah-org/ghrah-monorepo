import type { ObserverHost, ObserverRequestError } from "./host-contract.ts";

function requestError(data: unknown, status: number): ObserverRequestError {
  const payload = data !== null && typeof data === "object" ? data : {};
  const code = "error" in payload && typeof payload.error === "string" ? payload.error : undefined;
  const effect = "effect" in payload && typeof payload.effect === "string" ? payload.effect : undefined;
  return Object.assign(new Error(code ?? `HTTP ${status}`), { code, effect });
}

/** 同源构件路由的统一浏览器入口。 */
export const host: ObserverHost = Object.freeze<ObserverHost>({
  async request(path, method = "GET", { body, signal } = {}) {
    const response = await fetch(path, {
      method, signal, cache: "no-store",
      ...(body === undefined ? {} : {
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      }),
    });
    if (!response.ok) {
      throw requestError(await response.json().catch(() => null), response.status);
    }
    return response.json();
  },
});
