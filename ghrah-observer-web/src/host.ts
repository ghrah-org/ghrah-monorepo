import { businessPath } from "./business-path.ts";
import type { ObserverConnection, ObserverHost } from "./host-contract.ts";
import { decodeResponse, interrupted } from "./response.ts";

/** 同源构件路由的统一浏览器入口。 */
export function createHost(connection: ObserverConnection): ObserverHost {
  return Object.freeze<ObserverHost>({
    connection,
    async request(path, method = "GET", { body, signal } = {}) {
      if (signal?.aborted) throw interrupted(signal);
      const url = businessPath(path, method, false, body !== undefined);
      const payload = body === undefined ? {} : {
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      };
      let response: Response | undefined;
      let text: string;
      try {
        response = await fetch(url, { method, signal, cache: "no-store", ...payload });
        text = await response.text();
      } catch {
        throw interrupted(signal, response?.status);
      }
      return decodeResponse(response.status, text);
    },
    upload(path, file, { signal, onProgress } = {}) {
      return new Promise((resolve, reject) => {
        if (signal?.aborted) { reject(interrupted(signal)); return; }
        const url = businessPath(path, "POST", true, true);
        const transport = new XMLHttpRequest();
        const abort = () => transport.abort();
        function done() {
          signal?.removeEventListener("abort", abort);
          transport.upload.onprogress = null;
          transport.onload = transport.onerror = transport.ontimeout = transport.onabort = null;
        }
        const form = new FormData();
        form.append("file", file, file.name);
        transport.open("POST", url);
        transport.responseType = "text";
        transport.upload.onprogress = (event) => {
          if (event.lengthComputable && event.total) onProgress?.(event.loaded / event.total);
        };
        transport.onload = () => {
          done();
          try { resolve(decodeResponse(transport.status, transport.responseText)); }
          catch (error) { reject(error); }
        };
        transport.onerror = transport.ontimeout = () => { done(); reject(interrupted(signal)); };
        transport.onabort = () => {
          done();
          reject(interrupted(signal?.aborted ? signal : AbortSignal.abort()));
        };
        signal?.addEventListener("abort", abort, { once: true });
        try { transport.send(form); }
        catch { done(); reject(interrupted(signal)); }
      });
    },
  });
}
