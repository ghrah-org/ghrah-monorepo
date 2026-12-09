import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";

interface Token {
  readonly default: string;
  readonly dark?: string;
}

const source = new URL("tokens.json", import.meta.url);
const { tokens }: { readonly tokens: Record<string, Token> } = JSON.parse(readFileSync(source, "utf8"));
const defaults = Object.entries(tokens).map(([name, token]) => {
  const value = token.dark === undefined ? token.default : `light-dark(${token.default}, ${token.dark})`;
  return `  --ghrah-ui-${name}: ${value};`;
});
const css = `:root {
  color-scheme: light dark;
${defaults.join("\n")}
}
`;

const output = new URL("dist/", import.meta.url);
mkdirSync(output, { recursive: true });
writeFileSync(new URL("theme.css", output), css);
copyFileSync(source, new URL("tokens.json", output));
