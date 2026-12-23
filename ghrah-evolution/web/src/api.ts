/** 自进化模块自有 HTTP 适配：只经 Observer host.request，绝不跨模块取数据。 */
import type { ObserverHost, ObserverJson } from "@ghrah/observer-web/host";
import type {
  CandidateActionInput, CandidateView, EvolutionListFilter, EvolutionPolicy, PublishActionInput,
  ReviewActionInput, RunPage, RunView, SubmitReceipt, SubmitRunInput,
} from "./model.ts";
import {
  decodeCandidate, decodePolicies, decodeRunPage, decodeRunView, decodeSubmitReceipt,
  EvolutionRequestError,
} from "./model.ts";

const BASE = "/api/evolution";

export class EvolutionApi {
  readonly #host: ObserverHost;
  constructor(host: ObserverHost) {
    this.#host = host;
  }

  async #post(path: string, body: unknown, signal?: AbortSignal): Promise<unknown> {
    try {
      return await this.#host.request(`${BASE}${path}`, "POST", { body: body as ObserverJson, ...(signal ? { signal } : {}) });
    } catch (cause) {
      if (cause instanceof EvolutionRequestError) throw cause;
      const value = (typeof cause === "object" && cause !== null ? cause : {}) as { code?: unknown; message?: unknown };
      throw new EvolutionRequestError(
        typeof value.code === "string" ? value.code : "REQUEST_FAILED",
        typeof value.message === "string" && value.message ? value.message : "请求自进化服务失败，请稍后重试",
      );
    }
  }

  async listPolicies(signal?: AbortSignal): Promise<readonly EvolutionPolicy[]> {
    return decodePolicies(await this.#post("/policies/list", {}, signal));
  }

  async listRuns(filter: EvolutionListFilter = {}, signal?: AbortSignal): Promise<RunPage> {
    const body: Record<string, unknown> = {};
    if (filter.status && filter.status !== "all") body.status = filter.status;
    if (filter.cursor) body.cursor = filter.cursor;
    if (filter.limit !== undefined) body.limit = filter.limit;
    if (filter.policyId) body.policy_id = filter.policyId;
    if (filter.targetId) body.target_id = filter.targetId;
    return decodeRunPage(await this.#post("/runs/list", body, signal));
  }

  async getRun(runId: string, signal?: AbortSignal): Promise<RunView> {
    return decodeRunView(await this.#post("/runs/get", { run_id: runId }, signal));
  }

  async submitRun(input: SubmitRunInput, signal?: AbortSignal): Promise<SubmitReceipt> {
    return decodeSubmitReceipt(await this.#post("/runs/submit", {
      idempotency_key: input.idempotencyKey,
      source: {
        project_id: input.source.project_id.trim(), agent_id: input.source.agent_id.trim(),
        branch_id: input.source.branch_id.trim(), execution_generation: input.source.execution_generation,
        through_turn_id: input.source.through_turn_id.trim(),
      },
      target: { kind: "ability_version", id: input.target.id.trim(), digest: input.target.digest.trim(), member: input.target.member.trim() },
      policy_id: input.policyId,
    }, signal));
  }

  async cancelRun(input: CandidateActionInput, signal?: AbortSignal): Promise<unknown> {
    return this.#post("/runs/cancel", {
      run_id: input.candidateId, expected_revision: input.expectedRevision, idempotency_key: input.idempotencyKey,
    }, signal);
  }

  async getCandidate(candidateId: string, signal?: AbortSignal): Promise<CandidateView> {
    return decodeCandidate(await this.#post("/candidates/get", { candidate_id: candidateId }, signal));
  }

  async reassess(input: CandidateActionInput, signal?: AbortSignal): Promise<unknown> {
    return this.#post("/candidates/reassess", {
      candidate_id: input.candidateId, expected_revision: input.expectedRevision, idempotency_key: input.idempotencyKey,
    }, signal);
  }

  async approve(input: ReviewActionInput, signal?: AbortSignal): Promise<unknown> {
    return this.#post("/candidates/approve", {
      candidate_id: input.candidateId, expected_revision: input.expectedRevision,
      expected_gate_digest: input.expectedGateDigest, idempotency_key: input.idempotencyKey,
      ...(input.note ? { note: input.note } : {}),
    }, signal);
  }

  async reject(input: ReviewActionInput, signal?: AbortSignal): Promise<unknown> {
    return this.#post("/candidates/reject", {
      candidate_id: input.candidateId, expected_revision: input.expectedRevision,
      expected_gate_digest: input.expectedGateDigest, idempotency_key: input.idempotencyKey,
      ...(input.note ? { note: input.note } : {}),
    }, signal);
  }

  async publish(input: PublishActionInput, signal?: AbortSignal): Promise<unknown> {
    return this.#post("/candidates/publish", {
      candidate_id: input.candidateId, expected_revision: input.expectedRevision,
      gate_digest: input.expectedGateDigest, review_id: input.reviewId,
      idempotency_key: input.idempotencyKey,
    }, signal);
  }
}
