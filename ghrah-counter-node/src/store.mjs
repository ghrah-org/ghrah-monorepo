import { randomUUID } from "node:crypto";
import {
  closeSync, constants, fsyncSync, mkdirSync, openSync, readFileSync, renameSync, unlinkSync,
  writeFileSync,
} from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";
import { ProviderFault } from "@ghrah/kernel-node";

const { acquire } = createRequire(import.meta.url)("../build/flock.node");
const utf8 = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });

export class CounterStore {
  #directory;
  #path;
  #lock;

  constructor(directory) {
    this.#directory = directory;
    this.#path = join(directory, "counter.json");
    mkdirSync(directory, { recursive: true });
    this.#lock = openSync(join(directory, "counter.lock"), "a");
    try {
      acquire(this.#lock);
      this.read();
    } catch (error) {
      this.close();
      throw error;
    }
  }

  read() {
    let content;
    try {
      content = readFileSync(this.#path);
    } catch (error) {
      if (error.code === "ENOENT") return 0;
      throw error;
    }
    const record = JSON.parse(utf8.decode(content), (key, value, context) => {
      if ((key === "schema" || key === "value") &&
          (typeof value !== "number" || !/^-?(0|[1-9][0-9]*)$/.test(context.source))) {
        throw new Error("计数文件的 schema 或数值无效");
      }
      return value;
    });
    if (!record || record.schema !== 1 || !Number.isSafeInteger(record.value) ||
        record.value < 0 || Object.keys(record).length !== 2) {
      throw new Error("计数文件的 schema 或数值无效");
    }
    return record.value;
  }

  increment() {
    if (this.#lock === undefined) {
      throw new ProviderFault("COUNTER_CLOSED", "计数实例已关闭", "NO_EFFECT");
    }
    const previous = this.read();
    if (previous >= Number.MAX_SAFE_INTEGER) {
      throw new ProviderFault("COUNTER_LIMIT", "计数已达到上限", "NO_EFFECT");
    }
    const value = previous + 1;
    const candidate = join(this.#directory, `.counter-${randomUUID()}`);
    let temporary;
    let replaced = false;
    try {
      const file = openSync(candidate, "wx", 0o600);
      temporary = candidate;
      try {
        writeFileSync(file, JSON.stringify({ schema: 1, value }), "utf8");
        fsyncSync(file);
      } finally {
        closeSync(file);
      }
      renameSync(temporary, this.#path);
      replaced = true;
      const directory = openSync(this.#directory, constants.O_RDONLY | constants.O_DIRECTORY);
      try {
        fsyncSync(directory);
      } finally {
        closeSync(directory);
      }
      return value;
    } catch (error) {
      // 原子替换前失败没有产生计数效果，之后失败无法确认断电存活。
      if (temporary && !replaced) {
        try {
          unlinkSync(temporary);
        } catch {
          // 保留原始持久化错误的效果证据。
        }
      }
      throw new ProviderFault(
        "COUNTER_WRITE_FAILED", "计数文件持久化失败", replaced ? "UNKNOWN" : "NO_EFFECT",
      );
    }
  }

  close() {
    if (this.#lock === undefined) return;
    closeSync(this.#lock);
    this.#lock = undefined;
  }
}
