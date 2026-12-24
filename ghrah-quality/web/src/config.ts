// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 独立部署适配配置。优先级：URL 查询（`?quality-api=` / `?api=`、`?quality-catalog=`、
 * `?quality-locale=`）> 组件 `config` prop > `window.__GHRAH_QUALITY_CONFIG__`。
 * 所有字段都只声明真实来源，不生成任何假端点/假能力包。
 */

import type { QualityRuntimeConfig, RawEndpoint, RawGroup, RawGroupsPayload } from "./types.ts";

declare global {
  interface Window {
    __GHRAH_QUALITY_CONFIG__?: unknown;
  }
}

type UnknownRecord = Record<string, unknown>;

function isRecord(value: unknown): value is UnknownRecord {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function stringValue(record: UnknownRecord, key: string): string | undefined {
  const value = record[key];
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

function parseSkills(value: unknown): RawGroupsPayload | RawGroup[] | undefined {
  if (Array.isArray(value)) return value as RawGroup[];
  if (isRecord(value) && Array.isArray(value.groups)) return { groups: value.groups as RawGroup[] };
  return undefined;
}

/** 读取外部 JSON/全局配置，丢弃类型不符的字段而不是信任它。 */
export function parseRuntimeConfig(value: unknown): QualityRuntimeConfig {
  if (!isRecord(value)) return {};
  const config: QualityRuntimeConfig = {};
  const apiBaseUrl = stringValue(value, "apiBaseUrl") ?? stringValue(value, "baseUrl");
  if (apiBaseUrl) config.apiBaseUrl = apiBaseUrl;
  const apiToken = stringValue(value, "apiToken") ?? stringValue(value, "token");
  if (apiToken) config.apiToken = apiToken;
  if (Array.isArray(value.endpoints)) config.endpoints = value.endpoints as RawEndpoint[];
  const skills = parseSkills(value.skills);
  if (skills) config.skills = skills;
  const catalogUrl = stringValue(value, "catalogUrl");
  if (catalogUrl) config.catalogUrl = catalogUrl;
  const locale = stringValue(value, "locale");
  if (locale === "zh-CN" || locale === "en-US") config.locale = locale;
  return config;
}

function mergeConfig(base: QualityRuntimeConfig, override: QualityRuntimeConfig): QualityRuntimeConfig {
  return {
    ...base,
    ...override,
    ...(base.endpoints && !override.endpoints ? { endpoints: base.endpoints } : {}),
    ...(base.skills && !override.skills ? { skills: base.skills } : {}),
  };
}

function readQuery(search: string): QualityRuntimeConfig {
  if (!search) return {};
  const params = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  const config: QualityRuntimeConfig = {};
  const api = params.get("quality-api") ?? params.get("api");
  if (api) config.apiBaseUrl = api;
  const catalog = params.get("quality-catalog");
  if (catalog) config.catalogUrl = catalog;
  const locale = params.get("quality-locale");
  if (locale === "zh-CN" || locale === "en-US") config.locale = locale;
  return config;
}

function readGlobal(): unknown {
  if (typeof window === "undefined") return undefined;
  return window.__GHRAH_QUALITY_CONFIG__;
}

function readLocationSearch(): string {
  if (typeof window === "undefined" || !window.location) return "";
  return window.location.search || "";
}

/** 解析最终运行时配置；纯函数便于单测注入 query/global。 */
export function resolveRuntimeConfig(
  propConfig?: QualityRuntimeConfig,
  search?: string,
  globalConfig?: unknown,
): QualityRuntimeConfig {
  const fromGlobal = parseRuntimeConfig(globalConfig === undefined ? readGlobal() : globalConfig);
  const fromProp = parseRuntimeConfig(propConfig);
  const fromQuery = readQuery(search === undefined ? readLocationSearch() : search);
  return mergeConfig(mergeConfig(fromGlobal, fromProp), fromQuery);
}

/** 组件可显式传入 locale；否则使用配置中的 locale（默认中文由 detectLocale 决定）。 */
export function configuredLocale(config: QualityRuntimeConfig, propLocale?: string): string | undefined {
  return propLocale || config.locale;
}
