import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";

interface Token {
  readonly default: string;
  readonly dark?: string;
}

const source = new URL("tokens.json", import.meta.url);
const { tokens }: { readonly tokens: Record<string, Token> } = JSON.parse(readFileSync(source, "utf8"));
const textSizes = Object.keys(tokens).filter((name) => name.startsWith("font-size-"));
const defaults = Object.entries(tokens).map(([name, token]) => {
  const value = name.startsWith("font-size-") ? `var(--ghrah-theme-${name}, ${token.default})`
    : token.dark === undefined ? token.default : `light-dark(${token.default}, ${token.dark})`;
  return `  --ghrah-ui-${name}: ${value};`;
});
const css = `:root {
  color-scheme: var(--ghrah-ui-color-scheme);
${defaults.join("\n")}
}

[data-ghrah-color-mode="light"] { --ghrah-ui-color-scheme: light; }
[data-ghrah-color-mode="dark"] { --ghrah-ui-color-scheme: dark; }
[data-ghrah-text-scale] {
${textSizes.map((name) =>
  `  --ghrah-ui-${name}: calc(var(--ghrah-text-scale, 1) * var(--ghrah-theme-${name}, ${tokens[name].default}));`
).join("\n")}
}
`;

const output = new URL("dist/", import.meta.url);
mkdirSync(output, { recursive: true });
writeFileSync(new URL("theme.css", output), css);
copyFileSync(source, new URL("tokens.json", output));
