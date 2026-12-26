// SPDX-License-Identifier: Apache-2.0
export function plainText(raw: string) {
  return raw.replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n");
}

function firstEnding(raw: string) {
  return raw.match(/\r\n?|\n/)?.[0] ?? "\n";
}

export function serializeText(original: string, text: string) {
  if (original && plainText(original) === text) return original;
  const ending = firstEnding(original);
  return (original.startsWith("\uFEFF") ? "\uFEFF" : "") + text.replaceAll("\n", ending);
}

/** 指示写入格式。未修改时保留混合换行，修改时沿用第一个换行符。 */
export function formatLabel(raw: string, changed: boolean) {
  const bom = raw.startsWith("\uFEFF") ? " BOM" : "";
  const ending = firstEnding(raw);
  const mixed = !changed && /[\r\n]/.test(raw.replaceAll(ending, ""));
  const lines = mixed ? "CR/LF*" : ending === "\r\n" ? "CRLF" : ending === "\r" ? "CR" : "LF";
  return `UTF-8${bom} · ${lines}`;
}
