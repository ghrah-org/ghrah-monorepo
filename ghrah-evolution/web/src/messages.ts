import { enMessages } from "./messages.en.ts";
import { zhMessages } from "./messages.zh.ts";

export type EvolutionLocale = "zh-CN" | "en";

type Dict = { readonly [key: string]: string | Dict };

const dictionaries: Record<EvolutionLocale, Dict> = {
  "zh-CN": zhMessages,
  en: enMessages,
};

/**
 * 宿主 index.html 声明 zh-CN；原始工作台还随 i18n locale 提供 en。
 * 这里保持同一份键路径（含 evolution. 前缀），不引入 vue-i18n 运行时。
 */
export function detectEvolutionLocale(): EvolutionLocale {
  if (typeof document !== "undefined") {
    const lang = document.documentElement?.lang?.toLowerCase() ?? "";
    if (lang.startsWith("en")) return "en";
    return "zh-CN";
  }
  if (typeof navigator !== "undefined" && navigator.language?.toLowerCase().startsWith("en")) return "en";
  return "zh-CN";
}

function lookup(dictionary: Dict, path: string): string | undefined {
  let node: string | Dict | undefined = dictionary;
  for (const part of path.split(".")) {
    if (typeof node !== "object" || node === null) return undefined;
    node = node[part];
  }
  return typeof node === "string" ? node : undefined;
}

export type Translate = (key: string, params?: Record<string, string | number>) => string;

/** 与 vue-i18n 的命名占位符一致：{name}；缺失参数时保留占位符。 */
export function createTranslator(locale: EvolutionLocale): Translate {
  const dictionary = dictionaries[locale] ?? dictionaries["zh-CN"];
  return (key, params) => {
    const template = lookup(dictionary, key);
    if (template === undefined) return key;
    if (!params) return template;
    return template.replace(/\{(\w+)\}/g, (match, name: string) => (name in params ? String(params[name]) : match));
  };
}

export function hasMessage(locale: EvolutionLocale, key: string): boolean {
  return lookup(dictionaries[locale] ?? dictionaries["zh-CN"], key) !== undefined;
}
