export interface Attempt {
  readonly id: string;
  readonly text: string;
}

export interface Draft {
  readonly text: string;
  readonly attempt: Attempt | null;
}

function isRecord(input: unknown): input is Record<string, unknown> {
  return typeof input === "object" && input !== null && !Array.isArray(input);
}

export function decodeDraft(input: unknown): Draft {
  if (!isRecord(input)) return { text: "", attempt: null };
  const { text, attempt } = input;
  return {
    text: typeof text === "string" ? text : "",
    attempt: isRecord(attempt) && typeof attempt.id === "string" && typeof attempt.text === "string"
      ? { id: attempt.id, text: attempt.text }
      : null,
  };
}
