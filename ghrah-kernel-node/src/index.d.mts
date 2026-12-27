// SPDX-License-Identifier: Apache-2.0
/** E1 只约定信封和字节载荷，业务类型由调用方的编解码器决定。 */
export type Metadata = Record<string, unknown>;
export type Effect = "NO_EFFECT" | "EFFECT_OCCURRED" | "UNKNOWN";
export interface Envelope {
  profile: "mechanism-e1";
  kind: "request" | "response" | "event";
  req_id: number;
  meta: Metadata;
  opaque_payload: Uint8Array | null;
  error: { code: string; message: string } | null;
}
export interface Port {
  messages(): AsyncIterable<Envelope>;
  send(message: Envelope): Promise<void>;
  close(): void;
}
export class Endpoint implements Port {
  constructor(fd: number);
  static connectPipe(path: string): Promise<Endpoint>;
  messages(): AsyncGenerator<Envelope>;
  send(message: Envelope): Promise<void>;
  close(): void;
}
export interface Payloads<T> {
  encode(value: T): Uint8Array;
  decode(data: Uint8Array | null): T;
}
export const jsonPayloads: Payloads<unknown>;
export class ProtocolError extends Error {}
export class KernelError extends Error {
  constructor(code: string, message: string, receipt?: Metadata);
  code: string;
  receipt?: Metadata;
}
export class ProviderFault extends Error {
  constructor(code: string, message: string, effect?: Effect);
  code: string;
  effect: Effect;
}

/** 只在当前处理器必须取得结果时传入。另起的任务不继承依赖。 */
export interface SynchronousOptions {
  context?: Context & { invocation_id: string };
}

export class Caller<T = unknown> {
  constructor(endpoint: Port, payloads: Payloads<T>);
  closed: Promise<void>;
  session: Metadata | null;
  hello(credential: string): Promise<Metadata>;
  open(path: string, options?: { actions?: string[]; base?: string | null }): Promise<Metadata & { handle_id: string }>;
  invoke(handle: string, action: string, value: T): Promise<string>;
  wait(invocation: string, timeoutMs?: number, options?: SynchronousOptions): Promise<Metadata & { value: T | undefined }>;
  cancel(invocation: string): Promise<Metadata>;
  closeReference(reference: string): Promise<Metadata>;
  call(handle: string, action: string, value: T, options?: SynchronousOptions): Promise<T | undefined>;
  close(): Promise<void>;
}

type Result<T> = T | Promise<T>;
export interface Context extends Metadata {
  principal: string;
  session_id: string;
  scheme_id: string;
}
export interface ProviderOptions<T> {
  enrollment: string;
  schemes: { name: string; contract: string; actions: string[] }[];
  payloads: Payloads<T>;
  open(context: Context, path: string): Result<Metadata>;
  invoke(context: Context & { invocation_id: string }, action: string, value: T,
    signal: AbortSignal): Result<{ effect: Effect; value: T }>;
  close?(schemeId: string, objectId: string): Result<void>;
}
export class Provider<T = unknown> {
  constructor(endpoint: Port, options: ProviderOptions<T>);
  serve(): Promise<void>;
}
export function connectWorker<T>(payloads: Payloads<T>, args?: string[]): Promise<{
  providerEndpoint: Endpoint;
  caller: Caller<T>;
  enrollment: string;
  configuration: Metadata;
}>;
