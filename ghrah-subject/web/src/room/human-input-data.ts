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

export interface HumanInput {
  readonly request_id: string;
  readonly expires_at: number;
  readonly questions: readonly AskQuestion[];
}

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
  return object(value) && typeof value.request_id === "string" && Number.isSafeInteger(value.expires_at)
    && Array.isArray(value.questions) && value.questions.length > 0 && value.questions.every(isQuestion);
}
