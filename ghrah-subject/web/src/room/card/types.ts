// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
// SPDX-License-Identifier: Apache-2.0

export type TurnStatus =
  | "open"
  | "waiting_hitl"
  | "waiting_human_input"
  | "closed"
  | "failed"
  | "aborted"
  | "interrupted"
  | "rolled_back";
export type ActivityPhase =
  | "queued"
  | "preparing"
  | "generating"
  | "model_returned"
  | "recent_step"
  | "drafting"
  | "stale";

export interface TurnCardView {
  readonly turn_id: string;
  readonly agent_name: string;
  readonly session_id: string;
  readonly status: TurnStatus;
  readonly turn_index: number;
  readonly opened_at: string;
  readonly waiting_since?: string | null;
  readonly abort_reason?: string | null;
  readonly incomplete_node_id?: string | null;
  readonly parent_turn_id?: string | null;
  readonly recovery_branch_id?: string | null;
  readonly stats: {
    readonly node_count: number;
    readonly steps: number;
    readonly duration_ms: number | null;
    readonly token_input: number | null;
    readonly token_output: number | null;
    readonly cache_hit_rate: number | null;
  };
}

export interface RoomActivity {
  readonly startedAt: number;
  readonly phase: ActivityPhase;
  readonly steps: number;
  readonly lastSignalAt?: number;
  readonly responseAt?: number;
  readonly ability?: string;
  readonly preview?: string;
}

export type ContentBlock =
  | { readonly type: "text"; readonly text: string }
  | {
      readonly type: "reasoning";
      readonly reasoning: string;
      readonly incomplete?: boolean;
    }
  | {
      readonly type: "image" | "file" | "video";
      readonly url?: string;
      readonly base64?: string;
      readonly mime_type?: string;
      readonly filename?: string;
      readonly poster?: string;
    }
  | {
      readonly type: "audio";
      readonly mime_type: string;
      readonly data: string;
    }
  | {
      readonly type: "tool_call";
      readonly name: string;
      readonly arguments: string;
    }
  | {
      readonly type: "tool_result";
      readonly name?: string;
      readonly tool_call_id: string;
      readonly success: boolean;
      readonly content: string;
      readonly error?: string;
    }
  | {
      readonly type: "error";
      readonly error_type: string;
      readonly message: string;
    };

export interface CardMessage {
  readonly role: string;
  readonly source?: string;
  readonly content_blocks: readonly ContentBlock[];
}

export interface ActionNode {
  readonly id: string;
  readonly timestamp?: string;
  readonly is_snapshot?: boolean;
  readonly metadata: Readonly<Record<string, unknown>>;
  readonly ability_names: readonly string[];
  readonly messages_delta: readonly CardMessage[];
  readonly messages_snapshot?: readonly CardMessage[];
  readonly action_results: readonly {
    readonly action_result?: { readonly outcome: string } | null;
  }[];
}

export interface TurnDetailView {
  readonly turn: Pick<TurnCardView, "turn_id" | "agent_name" | "session_id">;
  readonly nodes: readonly ActionNode[];
  readonly steps_before?: number;
  readonly next_before_node_id?: string | null;
}

export interface TranscriptDeliveryView {
  readonly delivery_id: string;
  readonly recipient_id: string;
  readonly turn_id: string | null;
  readonly display_state: string;
  readonly delivery_policy?: string;
  readonly queue_position: number;
  readonly injection_step: number | null;
  readonly queue_reason?: string | null;
  readonly blocked_reason?: string | null;
  readonly error?: string | null;
  readonly cancelable?: boolean;
}

export interface TranscriptEntryView {
  readonly entry_id: string;
  readonly author: string;
  readonly author_type: "human" | "agent" | "system";
  readonly content: string;
  readonly blocks?: readonly ContentBlock[];
  readonly ability?: string;
  readonly timestamp: number;
  readonly targets: readonly string[];
  readonly deliveries: readonly TranscriptDeliveryView[];
  readonly insert_before_turn_id?: string | null;
  readonly injection_step?: number | null;
  readonly human_state?: string | null;
}

export type ReplyType =
  | { readonly kind: "boolean" | "text" }
  | { readonly kind: "choice"; readonly maxSelections: number }
  | {
      readonly kind: "object";
      readonly fields: readonly { readonly key: string }[];
    };

export interface WaitRequest {
  readonly requestId: string;
  readonly turnId: string;
  readonly agentId: string;
  readonly prompt: string;
  readonly reply: ReplyType;
  readonly context: {
    readonly abilityName?: string;
    readonly toolCall?: Readonly<Record<string, unknown>>;
  };
  readonly status:
    "pending" | "responded" | "expired" | "cancelled" | "orphaned";
}

export type AbortReceipt =
  | { readonly state: "confirmed" | "already-ended" | "result-pending" }
  | { readonly state: "not-found" | "offline" | "unconfirmed" }
  | { readonly state: "failed"; readonly reason: string };

export interface RoomCardActions {
  loadDetail?(turn: TurnCardView): void;
  loadEarlierNodes?(turn: TurnCardView, cursor: string): Promise<void>;
  openApproval?(request: WaitRequest): void | Promise<void>;
  abort?(turn: TurnCardView): Promise<AbortReceipt>;
  refresh?(turn: TurnCardView): Promise<void>;
  openRecovery?(turn: TurnCardView): Promise<boolean>;
}
