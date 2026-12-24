// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 创建对话框的选择器目录加载：优先保留 origin 的 `/api/v1/agentconf/endpoints`
 * 与 `/api/v1/ability-package-groups` 请求；独立部署可通过运行时配置提供静态
 * 目录或 `catalogUrl`。任何失败只记录真实错误、返回空选项，不伪造条目。
 */

import { ref } from "vue";

import {
  errorText,
  normalizeEndpoints,
  normalizeSkills,
  parseErrorPayload,
  type FetchLike,
  type QualityApi,
} from "./api.ts";
import type {
  QualityEndpointOption,
  QualityRuntimeConfig,
  QualitySkillOption,
  RawEndpointsPayload,
  RawGroup,
  RawGroupsPayload,
} from "./types.ts";

export function createCatalog(config: QualityRuntimeConfig, api: QualityApi, fetchImpl: FetchLike | undefined) {
  const endpoints = ref<QualityEndpointOption[]>([]);
  const skills = ref<QualitySkillOption[]>([]);
  const endpointsError = ref<string | null>(null);
  const skillsError = ref<string | null>(null);
  const optionsLoading = ref(false);

  async function loadCatalogFromUrl(url: string): Promise<void> {
    if (!fetchImpl) throw new Error("fetch is unavailable");
    const response = await fetchImpl(url, { method: "GET", headers: { accept: "application/json" } });
    if (!response.ok) {
      let payload: unknown = null;
      try {
        payload = await response.json();
      } catch {
        payload = null;
      }
      throw parseErrorPayload(payload, response.status, response.statusText ?? "");
    }
    const payload: unknown = await response.json();
    if (payload === null || typeof payload !== "object") {
      throw new Error("catalog payload must be a JSON object with endpoints and skills");
    }
    const catalog = payload as {
      endpoints?: RawEndpointsPayload["endpoints"];
      skills?: RawGroupsPayload | RawGroup[];
    };
    // normalize* 会校验数组是否存在；缺字段/类型不符时抛错并进入手工输入。
    endpoints.value = normalizeEndpoints(catalog.endpoints as RawEndpointsPayload["endpoints"]);
    skills.value = normalizeSkills(catalog.skills as RawGroupsPayload | RawGroup[]);
    endpointsError.value = null;
    skillsError.value = null;
  }

  async function loadCatalog(): Promise<void> {
    optionsLoading.value = true;
    endpointsError.value = null;
    skillsError.value = null;
    try {
      if (config.catalogUrl) {
        try {
          await loadCatalogFromUrl(config.catalogUrl);
        } catch (cause) {
          const detail = errorText(cause);
          endpointsError.value = detail;
          skillsError.value = detail;
        }
        return;
      }
      if (config.endpoints !== undefined) {
        try {
          endpoints.value = normalizeEndpoints(config.endpoints);
        } catch (cause) {
          endpoints.value = [];
          endpointsError.value = errorText(cause);
        }
      } else {
        try {
          endpoints.value = await api.loadEndpoints();
        } catch (cause) {
          endpoints.value = [];
          endpointsError.value = errorText(cause);
        }
      }
      if (config.skills !== undefined) {
        try {
          skills.value = normalizeSkills(config.skills);
        } catch (cause) {
          skills.value = [];
          skillsError.value = errorText(cause);
        }
      } else {
        try {
          skills.value = await api.loadSkills();
        } catch (cause) {
          skills.value = [];
          skillsError.value = errorText(cause);
        }
      }
    } finally {
      optionsLoading.value = false;
    }
  }

  return { endpoints, skills, endpointsError, skillsError, optionsLoading, loadCatalog };
}

export type SelectorCatalogController = ReturnType<typeof createCatalog>;
