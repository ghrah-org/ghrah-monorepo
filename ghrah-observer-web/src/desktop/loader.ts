import { bundled } from "./applications.ts";
import { t } from "./locale.ts";

export function bundledTitle(key: string): string | undefined {
  return key === bundled ? t.editor : undefined;
}

/** 仅过渡版使用已编入壳的模块。其余入口的同源制品地址由登记目录核定。 */
export async function loadApplication(url: string) {
  if (url.split("?")[0] === bundled) {
    const { TextEditor } = await import("./editor.ts");
    return { default: TextEditor };
  }
  return import(url);
}
