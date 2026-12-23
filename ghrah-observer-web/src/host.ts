import type {
  ObserverConnection, ObserverHost, ObserverRequestError, ObserverUi, ObserverUiContribution,
} from "./host-contract.ts";

const emptyContributions: readonly ObserverUiContribution[] = Object.freeze([]);
const emptyUi: ObserverUi = Object.freeze({
  contributions: emptyContributions,
  subscribe(listener: (contributions: readonly ObserverUiContribution[]) => void) {
    listener(emptyContributions);
    return () => {};
  },
});

function requestError(data: unknown, status: number): ObserverRequestError {
  const payload = data !== null && typeof data === "object" ? data : {};
  const code = "error" in payload && typeof payload.error === "string" ? payload.error : undefined;
  const effect = "effect" in payload && typeof payload.effect === "string" ? payload.effect : undefined;
  const message = "message" in payload && typeof payload.message === "string" ? payload.message : undefined;
  return Object.assign(new Error(message ?? code ?? `HTTP ${status}`), { code, effect });
}

/** 同源构件路由的统一浏览器入口。 */
export function createHost(connection: ObserverConnection, ui: ObserverUi = emptyUi): ObserverHost {
  return Object.freeze<ObserverHost>({
    connection,
    ui,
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
    upload(path, file, { signal, onProgress } = {}) {
      return new Promise((resolve, reject) => {
        if (signal?.aborted) { reject(signal.reason); return; }
        const transport = new XMLHttpRequest();
        const abort = () => transport.abort();
        function done() { signal?.removeEventListener("abort", abort); }
        transport.open("POST", path);
        transport.responseType = "json";
        transport.upload.onprogress = (event) => {
          if (event.lengthComputable && event.total) onProgress?.(event.loaded / event.total);
        };
        transport.onload = () => {
          done();
          if (transport.status >= 200 && transport.status < 300) resolve(transport.response);
          else reject(requestError(transport.response, transport.status));
        };
        transport.onerror = () => { done(); reject(new Error("上传连接失败")); };
        transport.onabort = () => { done(); reject(new DOMException("上传已取消", "AbortError")); };
        signal?.addEventListener("abort", abort, { once: true });
        const form = new FormData();
        form.append("file", file, file.name);
        transport.send(form);
      });
    },
  });
}
