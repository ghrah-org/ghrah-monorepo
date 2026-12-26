import type { ObserverHost, ObserverApplication } from "@ghrah/observer-web/host";

export const application = {
  title: "示例预览", minimumHost: 1, required: ["tabs"], optional: ["quote"],
} as const satisfies ObserverApplication;
export const minimumHost = application.minimumHost;

/** 无外借 Room 时仍可展示内容，不请求文件或桌面权限。 */
export default function Demo({ host }: { host: ObserverHost }): string {
  return host.hosting && host.quote ? "可引用选区" : "只读预览";
}
