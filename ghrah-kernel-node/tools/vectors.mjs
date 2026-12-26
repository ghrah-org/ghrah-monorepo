// SPDX-License-Identifier: Apache-2.0
import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";

const setDigest = "37cfa036deb86a2cc8817273f9dc605c12e5ebdd7a12f50c8f063f5ff9e87a54";
const sha256 = text => createHash("sha256").update(text).digest("hex");

function sourceBundle() {
  for (let root = import.meta.dirname; root !== dirname(root); root = dirname(root)) {
    const manifest = join(root, "contracts/kernel/vectors-v1.json");
    if (!existsSync(manifest)) continue;
    const bundle = JSON.parse(readFileSync(manifest, "utf8"));
    for (const item of bundle.files) {
      const path = resolve(root, item.source);
      if (relative(root, path).startsWith("..")) throw new Error("协议样本超出源码目录");
      item.text = readFileSync(path, "utf8");
    }
    return bundle;
  }
  throw new Error("请用 GHRAH_KERNEL_VECTORS 指定向量包");
}

function checkVersion(name, value) {
  if (value !== 1) throw new Error(`${name} 版本 ${value} 不兼容，仅支持 1`);
}

export function validate(bundle) {
  checkVersion("归档格式", bundle.schema);
  checkVersion("向量集", bundle.version);
  if (bundle.profile !== "mechanism-e1") throw new Error("仅支持 mechanism-e1");
  const files = Object.create(null);
  const rows = [];
  for (const { name, text, sha256: digest } of bundle.files) {
    if (Object.hasOwn(files, name)) throw new Error(`样本文件重复 ${name}`);
    const value = JSON.parse(text);
    if (name === "mapping/contract" || name === "rpc/contract") checkVersion(name, value.version);
    if (sha256(text) !== digest) throw new Error(`样本摘要不符 ${name}`);
    files[name] = value;
    rows.push(`${name} ${digest}\n`);
  }
  const frames = Object.create(null);
  for (const key of ["base", "mapping/e1-vectors", "rpc/e1-vectors"]) {
    for (const [name, frame] of Object.entries(files[key] ?? {})) {
      if (Object.hasOwn(frames, name)) throw new Error(`向量名称重复 ${name}`);
      frames[name] = frame;
    }
  }
  if (sha256(rows.sort().join("")) !== setDigest) {
    throw new Error("向量集 v1 文件缺失、多余或混用版本");
  }
  return { ...files, frames };
}

const input = process.env.GHRAH_KERNEL_VECTORS;
export const samples = validate(input === undefined ? sourceBundle() : JSON.parse(readFileSync(input, "utf8")));
