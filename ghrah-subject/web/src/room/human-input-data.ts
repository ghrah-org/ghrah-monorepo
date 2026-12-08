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
  readonly file_path: string;
  readonly bytes: number;
  readonly overwrite: boolean;
  readonly preview: string;
  readonly truncated: boolean;
}

export type HumanInput = AskInput | WorkspaceWriteInput;
export type WriteApproval = { approve: boolean };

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
  if (!object(value) || typeof value.request_id !== "string" || !Number.isSafeInteger(value.expires_at)) {
    return false;
  }
  if (value.kind === "workspace_write") {
    return typeof value.file_path === "string" && typeof value.bytes === "number"
      && Number.isSafeInteger(value.bytes) && value.bytes >= 0 && typeof value.overwrite === "boolean"
      && typeof value.preview === "string" && typeof value.truncated === "boolean";
  }
  return (value.kind === undefined || value.kind === "ask")
    && Array.isArray(value.questions) && value.questions.length > 0 && value.questions.every(isQuestion);
}
