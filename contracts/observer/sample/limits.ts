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
// @ts-expect-error 未协商文件能力前不能调用。
host.files.open();
// @ts-expect-error 保存不能接受任意路径。
host.files?.save("/private.txt", "正文", false);
// @ts-expect-error 不能给其他标签指定标题。
host.setTabLabel?.("另一个标签", "名称");
