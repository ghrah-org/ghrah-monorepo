// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

export type EvolutionStageName = "ingest" | "analysis" | "synthesis" | "aggregate" | "evaluation";

export interface EvolutionStageState {
  stage: EvolutionStageName;
  status: string;
  revision: number;
  schema_version: number;
  payload_sha256: string;
  created_at: string;
  updated_at: string;
  payload_bytes: number;
  payload: Record<string, any>;
}

export interface EvolutionTaskView {
  schema_version: string;
  task: {
    task_id: string;
    status: string;
    created_at: string;
    started_at: string | null;
    finished_at: string | null;
    duration_ms: number | null;
    running_since?: string | null;
    result_version: string | null;
    error_code: string | null;
    error_detail: string | null;
    revision: number;
  };
  context: Record<string, any>;
  context_meta: {
    schema_version: number;
    revision: number;
    sha256: string;
    bytes: number;
    created_at: string;
    updated_at: string;
  };
  members: Array<Record<string, any>>;
  subtasks: Array<Record<string, any>>;
  stages: Partial<Record<EvolutionStageName, EvolutionStageState>>;
  stage_order: EvolutionStageName[];
  report: Record<string, any> | null;
  storage: {
    measure: string;
    rows: Record<string, number>;
    bytes: {
      context: number;
      stages: Record<string, number>;
      stage_total: number;
      context_plus_stages: number;
    };
  };
  capabilities: Record<string, boolean>;
  etag: string;
}
