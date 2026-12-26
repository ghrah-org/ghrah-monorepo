import type { ObserverHost, ObserverHostVersion } from "@ghrah/observer-web/host";

declare const host: ObserverHost;
// @ts-expect-error v1 不承诺下一版的能力。
const incompatible: ObserverHostVersion = 2;
// @ts-expect-error 普通挂载没有必选的选区接收端。
host.quote("选区");
// @ts-expect-error 宿主类型不包含任意本机路径读取权限。
host.readFile("/private.txt");
// @ts-expect-error 网关方法受限。
host.request("/settings", "DELETE");
