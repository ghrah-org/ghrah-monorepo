import { object } from "./attachment-data.ts";

interface AskOption {
  readonly value: string;
  readonly label: string;
  readonly description?: string;
}

interface AskPrompt {
  readonly id: string;
  readonly prompt: string;
}

type AskQuestion = (AskPrompt & { readonly kind: "text" }) | (AskPrompt & {
  readonly kind: "choice";
  readonly options: readonly AskOption[];
  readonly multiple?: boolean;
  readonly allow_other?: boolean;
});

interface InputRequest {
  readonly request_id: string;
  readonly expires_at: number;
}

export interface AskInput extends InputRequest {
  readonly kind?: "ask";
  readonly questions: readonly AskQuestion[];
}

export interface WorkspaceWriteInput extends InputRequest {
  readonly kind: "workspace_write";
  readonly request_reason?: string;
  readonly reason?: string;
  readonly file_path: string;
  readonly bytes: number;
  readonly overwrite: boolean;
  readonly preview: string;
  readonly truncated: boolean;
}

export interface WorkspaceShellInput extends InputRequest {
  readonly kind: "workspace_shell";
  readonly command: string;
  readonly cwd: string;
  readonly read_roots: readonly string[];
  readonly write_roots: readonly string[];
  readonly timeout_ms: number;
}

export interface OperationInput extends InputRequest {
  readonly kind: "operation_request";
  readonly principal: string;
  readonly operation: string;
  readonly effects: readonly string[];
  readonly target: string;
  readonly impact: string;
  readonly reason: string;
  readonly request_reason: string;
}

export type ApprovalInput = WorkspaceWriteInput | WorkspaceShellInput | OperationInput;
export type HumanInput = AskInput | ApprovalInput;
export type ApprovalAnswer = { approve: boolean };

export type AskAnswer = { id: string; text: string }
  | { id: string; selected: string[]; other?: string };

function isOption(value: unknown): value is AskOption {
  return object(value) && typeof value.value === "string" && typeof value.label === "string"
    && (value.description === undefined || typeof value.description === "string");
}

function isQuestion(value: unknown): value is AskQuestion {
  return object(value) && typeof value.id === "string" && typeof value.prompt === "string"
    && (value.kind === "text" || (value.kind === "choice" && Array.isArray(value.options)
      && value.options.every(isOption)
      && (value.multiple === undefined || typeof value.multiple === "boolean")
      && (value.allow_other === undefined || typeof value.allow_other === "boolean")));
}

export function isHumanInput(value: unknown): value is HumanInput {
  if (!object(value) || typeof value.request_id !== "string"
      || !/^[A-Za-z0-9_.-]{1,128}$/.test(value.request_id) || !Number.isSafeInteger(value.expires_at)) {
    return false;
  }
  if (value.kind === "operation_request") {
    const nonblank = (s: unknown) => typeof s === "string" && s.trim().length > 0;
    return [value.principal, value.operation, value.target, value.impact,
      value.reason, value.request_reason].every(nonblank)
      && Array.isArray(value.effects) && value.effects.every(nonblank);
  }
  if (value.kind === "workspace_write") {
    const legacy = value.request_reason === undefined && value.reason === undefined;
    const requested = typeof value.request_reason === "string" && value.request_reason.trim().length > 0
      && typeof value.reason === "string" && value.reason.trim().length > 0;
    return (legacy || requested) && typeof value.file_path === "string" && typeof value.bytes === "number"
      && Number.isSafeInteger(value.bytes) && value.bytes >= 0 && typeof value.overwrite === "boolean"
      && typeof value.preview === "string" && typeof value.truncated === "boolean";
  }
  if (value.kind === "workspace_shell") {
    return typeof value.command === "string" && typeof value.cwd === "string"
      && Array.isArray(value.read_roots) && value.read_roots.every((root) => typeof root === "string")
      && Array.isArray(value.write_roots) && value.write_roots.every((root) => typeof root === "string")
      && typeof value.timeout_ms === "number" && Number.isSafeInteger(value.timeout_ms)
      && value.timeout_ms > 0;
  }
  return (value.kind === undefined || value.kind === "ask")
    && Array.isArray(value.questions) && value.questions.length > 0 && value.questions.every(isQuestion);
}
