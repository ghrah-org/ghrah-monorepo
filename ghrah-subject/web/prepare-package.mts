// SPDX-License-Identifier: Apache-2.0
// esbuild 会将依赖的相对位置写进模块注释。沿用已发行包的两级目录深度。
import { cpSync, mkdirSync } from "node:fs";

const project = "packages/project";
mkdirSync(project, { recursive: true });
for (const input of ["package.json", "pnpm-lock.yaml", "tsconfig.json", "src"]) {
  cpSync(input, project + "/" + input, { recursive: true });
}
