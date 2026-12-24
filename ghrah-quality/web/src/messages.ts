// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** 文案表与翻译器：节点原样来自 origin zh-CN.ts / en.ts，不发明新业务文案。 */

import { en } from "./messages.en.ts";
import { zh } from "./messages.zh.ts";
import type { QualityTranslator } from "./types.ts";

export type Locale = "zh-CN" | "en-US";
type MessageTable = typeof zh;

/** `en` 必须与 `zh` 具有完全相同的节点形状。 */
const tables: Record<Locale, MessageTable> = {
  "zh-CN": zh,
  "en-US": en,
};

function lookup(table: MessageTable, key: string): string {
  let current: unknown = table;
  for (const part of key.split(".")) {
    if (current === null || typeof current !== "object" || !(part in current)) return "";
    current = (current as Record<string, unknown>)[part];
  }
  return typeof current === "string" ? current : "";
}

/** 解析文案键；缺省回退中文、再回退键本身，便于发现遗漏。 */
export function translate(locale: Locale, key: string, params?: Record<string, string | number>): string {
  const template = lookup(tables[locale], key) || lookup(tables["zh-CN"], key) || key;
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (whole, name: string) =>
    name in params ? String(params[name]) : whole,
  );
}

export function createTranslator(readLocale: () => Locale): QualityTranslator {
  return (key, params) => translate(readLocale(), key, params);
}

/** 默认中文；显式 locale/配置优先，其次 html lang 与浏览器语言。 */
export function detectLocale(preferred?: string | null): Locale {
  const candidate = (preferred ?? "").trim().toLowerCase();
  if (candidate.startsWith("en")) return "en-US";
  if (candidate.startsWith("zh")) return "zh-CN";
  if (typeof document !== "undefined") {
    const lang = (document.documentElement.lang || "").toLowerCase();
    if (lang.startsWith("en")) return "en-US";
  }
  if (typeof navigator !== "undefined") {
    const lang = (navigator.language || "").toLowerCase();
    if (lang.startsWith("en")) return "en-US";
  }
  return "zh-CN";
}

export function otherLocale(locale: Locale): Locale {
  return locale === "zh-CN" ? "en-US" : "zh-CN";
}
