import type { ObserverHost, ObserverHostVersion } from "@ghrah/observer-web/host";

export const minimumHost: ObserverHostVersion = 1;

/** 无外借 Room 时仍可展示内容，不请求文件或桌面权限。 */
export default function Demo({ host }: { host: ObserverHost }): string {
  return host.hosting && host.quote ? "可引用选区" : "只读预览";
}
