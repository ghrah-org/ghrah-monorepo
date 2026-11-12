// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";

import { classifyHttpFailure } from "./failure-kind.js";
import { HttpError } from "./http.js";

function httpError(status: number, code: string): HttpError {
  return new HttpError({ code, status, message: code });
}

describe("classifyHttpFailure", () => {
  it("maps client errors by their wire code", () => {
    expect(classifyHttpFailure(httpError(400, "invalid_request"))).toBe("invalid");
    expect(classifyHttpFailure(httpError(400, "invalid_change"))).toBe("invalid");
    expect(classifyHttpFailure(httpError(403, "access_denied"))).toBe("denied");
    expect(classifyHttpFailure(httpError(404, "not_found"))).toBe("missing");
    expect(classifyHttpFailure(httpError(409, "conflict"))).toBe("conflict");
  });

  it("treats a disabled management API as unavailable", () => {
    expect(classifyHttpFailure(httpError(503, "capability_unavailable"))).toBe("unavailable");
  });

  it("treats transport failures and other 5xx responses as unreachable", () => {
    expect(classifyHttpFailure(httpError(0, "unavailable"))).toBe("unreachable");
    expect(classifyHttpFailure(httpError(500, "internal"))).toBe("unreachable");
    expect(classifyHttpFailure(httpError(503, "unavailable"))).toBe("unreachable");
    expect(classifyHttpFailure(new Error("socket hang up"))).toBe("unreachable");
  });
});
