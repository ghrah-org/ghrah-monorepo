import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const component = fileURLToPath(new URL(".", import.meta.url));
const nodeHeaders = [
  process.env.NODE_INCLUDE_DIR,
  join(dirname(process.execPath), "..", "include", "node"),
].filter(Boolean).find((directory) => existsSync(join(directory, "node_api.h")));
if (!nodeHeaders) throw new Error("未找到 Node-API 头文件，请设置 NODE_INCLUDE_DIR");

mkdirSync(join(component, "build"), { recursive: true });
const linker = process.platform === "darwin" ? ["-bundle", "-undefined", "dynamic_lookup"] : ["-shared"];
const result = spawnSync(process.env.CC || "cc", [
  ...linker, "-fPIC", "-Wall", "-Wextra", "-I", nodeHeaders,
  join(component, "native", "flock.c"), "-o", join(component, "build", "flock.node"),
], { stdio: "inherit" });
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
