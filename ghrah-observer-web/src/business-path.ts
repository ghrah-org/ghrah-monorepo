/** 与后端精确匹配相同的路径语法。拒绝歧义输入，不先做 URL 归一化。 */
export function businessPath(path: string, method: string, upload: boolean, hasBody: boolean): string {
  const origin = globalThis.location?.origin;
  const relative = origin && typeof path === "string" && path.startsWith(origin + "/")
    ? path.slice(origin.length) : path;
  const pattern = upload
    ? /^\/api(?:\/[a-zA-Z0-9_-]+)+(?:\?upload_token=[0-9a-f]{32})?$/
    : /^\/api(?:\/[a-zA-Z0-9_-]+)+$/;
  if (typeof relative !== "string" || !pattern.test(relative)
    || (method !== "POST" && (method !== "GET" || upload || hasBody))) {
    throw Object.assign(new Error("宿主请求仅支持规范的同源业务路径和方法"), {
      kind: "validation", code: "INVALID_ARGUMENT", effect: "NOT_DISPATCHED",
    });
  }
  // 浏览器中锁定当前来源，页面中的 base 标签不能将请求转给其他站点。
  return origin ? origin + relative : relative;
}
