import type { ObserverJson } from "@ghrah/observer-web/host";
import type { JsonObject } from "./client.ts";

type Option = ObserverJson | undefined;
const mask = "**********";

function object(value: Option): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function parseConnectionOptions(text: string): JsonObject {
  try {
    const value: Option = JSON.parse(text);
    if (object(value)) return value;
  } catch {
    // 解析器错误可能含连接选项中的原始字符串。
  }
  throw new Error("连接选项必须是 JSON 对象。");
}

function get(options: JsonObject, key: string): Option {
  return Object.hasOwn(options, key) ? options[key] : undefined;
}

function equal(left: Option, right: Option): boolean {
  if (left === right) return true;
  if (object(left) && object(right)) {
    const keys = Object.keys(left);
    return keys.length === Object.keys(right).length && keys.every((key) => equal(left[key], get(right, key)));
  }
  return Array.isArray(left) && Array.isArray(right) && left.length === right.length
    && left.every((value, index) => equal(value, right[index]));
}

function containsMaskedValue(value: Option): boolean {
  return value === mask || (object(value) && Object.values(value).some(containsMaskedValue))
    || (Array.isArray(value) && value.some(containsMaskedValue));
}

export function mergeConnectionOptions(latest: string, original: string, edited: string, preferDraft: boolean) {
  const conflicts: string[] = [];
  const label = "连接选项";
  if (original === edited || !edited.trim()) return { options: latest, conflicts };

  function merge(current: Option, base: Option, draft: Option, path: string): Option {
    if (equal(base, draft) || equal(current, draft)) return current;
    if (object(current) && object(draft) && (base === undefined || object(base))) {
      const previous = base ?? {};
      const keys = new Set([...Object.keys(current), ...Object.keys(draft)]);
      return Object.fromEntries([...keys].flatMap((key) => {
        const value = merge(get(current, key), get(previous, key), get(draft, key), `${path}[${JSON.stringify(key)}]`);
        return value === undefined ? [] : [[key, value]];
      }));
    }
    // 掩码相同不能证明底层字符串未变。数组整体比较，避免按下标保留错位的凭据。
    if (equal(current, base) && !containsMaskedValue(current)) return draft;
    conflicts.push(path);
    return preferDraft ? draft : current;
  }

  try {
    const base = parseConnectionOptions(original);
    const draft = parseConnectionOptions(edited);
    if (equal(base, draft)) return { options: latest, conflicts };
    const current = parseConnectionOptions(latest);
    const merged = merge(current, base, draft, label);
    return { options: equal(current, merged) ? latest : JSON.stringify(merged, null, 2), conflicts };
  } catch {
    return { options: preferDraft ? edited : latest, conflicts: [label] };
  }
}
