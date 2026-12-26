// SPDX-License-Identifier: Apache-2.0
export function plainText(raw: string) {
  return raw.replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n");
}

export function serializeText(original: string, text: string) {
  if (original && plainText(original) === text) return original;
  const ending = original.match(/\r\n?|\n/)?.[0] ?? "\n";
  return (original.startsWith("\uFEFF") ? "\uFEFF" : "") + text.replaceAll("\n", ending);
}
