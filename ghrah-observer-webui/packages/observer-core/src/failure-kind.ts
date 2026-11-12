// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { HttpError } from "./http.js";

/** 管理面读取失败的稳定类别。界面按这个选文案，不直接展示 HTTP 状态。 */
export type FailureKind =
  | "invalid"
  | "denied"
  | "missing"
  | "conflict"
  | "unavailable"
  | "unreachable";

/**
 * 把一次失败收成 {@link FailureKind}。
 *
 * 网络失败在 HTTP 客户端里也使用 `unavailable`，但 `status` 为 0。
 * 503 且 `capability_unavailable` 才表示管理面未启用；其余 5xx 与断网都是 `unreachable`。
 */
export function classifyHttpFailure(error: unknown): FailureKind {
  if (!(error instanceof HttpError)) return "unreachable";
  if (error.status === 503 && error.code === "capability_unavailable") return "unavailable";
  if (error.status === 0 || error.status >= 500) return "unreachable";
  switch (error.code) {
    case "invalid_request":
    case "invalid_change":
      return "invalid";
    case "access_denied":
      return "denied";
    case "not_found":
      return "missing";
    case "conflict":
      return "conflict";
    default:
      return "unreachable";
  }
}
