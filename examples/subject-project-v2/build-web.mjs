// SPDX-License-Identifier: Apache-2.0
import { spawnSync } from "node:child_process";
import { cpSync, mkdirSync } from "node:fs";
import { join } from "node:path";

const [filter, workspace, ...files] = process.argv.slice(2);
const output = process.env.GHRAH_BUILD_OUTPUT;
if (!/^@ghrah\/[a-z-]+$/.test(filter ?? "") || !workspace || !output) {
  throw new Error("Web 构建需要工作区、包名与制品输出目录");
}

const [command, ...prefix] = process.platform === "win32" ? ["cmd.exe", "/d", "/c", "pnpm"] : ["pnpm"];
const result = spawnSync(command, [...prefix, "--filter", filter, "run", "build"], { stdio: "inherit" });
if (result.error) throw result.error;
if (result.status !== 0) process.exit(result.status ?? 1);
const source = join(workspace, "dist");
const assets = join(output, "assets");
if (files.length) {
  mkdirSync(assets, { recursive: true });
  for (const file of files) cpSync(join(source, file), join(assets, file));
} else {
  cpSync(source, assets, { recursive: true });
}
