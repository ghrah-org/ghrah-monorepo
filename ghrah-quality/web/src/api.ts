import type { ObserverHost, ObserverJson } from "@ghrah/observer-web/host";
import {
  decodeInspectionPage,
  decodeInspectionView,
  decodePolicies,
  decodeSubmitReceipt,
  type InspectionPage,
  type InspectionView,
  type QualityPolicy,
  type SubmitReceipt,
} from "./model.ts";

/** 质检页面消费的 HTTP 动作；路径是模块自己的同源 API，不经 Subject 代理。 */
export interface QualityApi {
  policies(signal?: AbortSignal): Promise<readonly QualityPolicy[]>;
  list(filter: QualityListFilter, signal?: AbortSignal): Promise<InspectionPage>;
  get(inspectionId: string, signal?: AbortSignal): Promise<InspectionView>;
  submit(input: QualitySubmitInput): Promise<SubmitReceipt>;
  cancel(input: QualityCancelInput): Promise<InspectionView>;
}

export interface QualityListFilter {
  readonly status?: string;
  readonly cursor?: string | null;
  readonly limit?: number;
}

export interface QualitySubjectInput {
  readonly kind: string;
  readonly id: string;
  readonly digest: string;
}

export interface QualitySubmitInput {
  readonly idempotencyKey: string;
  readonly subject: QualitySubjectInput;
  readonly policyId: string;
}

export interface QualityCancelInput {
  readonly inspectionId: string;
  readonly expectedRevision: number;
  readonly idempotencyKey: string;
}

function request(host: ObserverHost, path: string, body: ObserverJson, signal?: AbortSignal): Promise<unknown> {
  return host.request(path, "POST", { body, ...(signal ? { signal } : {}) });
}

/** 幂等键在用户编辑内容时更换；同一次重试保持原键。 */
export function newIdempotencyKey(): string {
  const random = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `quality-ui:${random}`;
}

/** 创建只发 quality 命名空间请求的客户端。 */
export function createQualityApi(host: ObserverHost): QualityApi {
  return {
    async policies(signal) {
      return decodePolicies(await request(host, "/api/quality/policies/list", {}, signal));
    },
    async list(filter, signal) {
      const body = {
        limit: filter.limit ?? 30,
        cursor: filter.cursor ?? null,
        status: filter.status ?? null,
        verdict: null,
        policy_id: null,
        subject_id: null,
      };
      return decodeInspectionPage(await request(host, "/api/quality/inspections/list", body, signal));
    },
    async get(inspectionId, signal) {
      return decodeInspectionView(await request(host, "/api/quality/inspections/get", { inspection_id: inspectionId }, signal));
    },
    async submit(input) {
      return decodeSubmitReceipt(await request(host, "/api/quality/inspections/submit", {
        idempotency_key: input.idempotencyKey,
        subject: {
          kind: input.subject.kind,
          id: input.subject.id,
          digest: input.subject.digest,
        },
        policy_id: input.policyId,
      }));
    },
    async cancel(input) {
      return decodeInspectionView(await request(host, "/api/quality/inspections/cancel", {
        inspection_id: input.inspectionId,
        expected_revision: input.expectedRevision,
        idempotency_key: input.idempotencyKey,
      }));
    },
  };
}

/** 将宿主错误码保留为可诊断信息，同时避免向用户泄露堆栈。 */
export function qualityErrorMessage(error: unknown, fallback = "质检请求失败，请稍后重试"): string {
  if (error && typeof error === "object") {
    const value = error as { readonly message?: unknown; readonly code?: unknown };
    const message = typeof value.message === "string" && value.message.trim() ? value.message.trim() : fallback;
    const code = typeof value.code === "string" && value.code.trim() ? value.code.trim() : "";
    return code && !message.includes(code) ? `${message}（${code}）` : message;
  }
  return fallback;
}

/** 区分“主动取消等待”和真实失败。 */
export function isAbortError(error: unknown): boolean {
  return Boolean(error && typeof error === "object" && "name" in error && (error as { name?: unknown }).name === "AbortError");
}
