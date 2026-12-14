import { once } from "node:events";
import { Socket, createConnection } from "node:net";
import { decode, encode } from "cborg";

export const PROFILE = "mechanism-e1";
export const MAX_FRAME = 64 * 1024;

export class ProtocolError extends Error {}

export function isRecord(value) {
  return value !== null && typeof value === "object" &&
    [Object.prototype, null].includes(Object.getPrototypeOf(value));
}

function checkEnvelope(message) {
  if (!isRecord(message) || message.profile !== PROFILE ||
      !["request", "response", "event"].includes(message.kind) ||
      !Number.isSafeInteger(message.req_id) || message.req_id <= 0 ||
      !isRecord(message.meta) ||
      (message.opaque_payload !== null && !(message.opaque_payload instanceof Uint8Array))) {
    throw new ProtocolError("无效的 mechanism-e1 信封");
  }
  const error = message.error;
  if (error !== null &&
      (!isRecord(error) || typeof error.code !== "string" || typeof error.message !== "string")) {
    throw new ProtocolError("无效的 mechanism-e1 错误");
  }
  return message;
}

export function envelope(kind, reqId, meta = {}, payload = null, error = null) {
  return { profile: PROFILE, kind, req_id: reqId, meta, opaque_payload: payload, error };
}

// 只核对引用格式与协商前提。当前 Node 端没有宿主交接能力。
export function referenceError(message, direction, allowed = false, generation = null) {
  if (!Object.hasOwn(message.meta, "rpc_payload_ref")) return null;
  const ref = message.meta.rpc_payload_ref;
  if (message.opaque_payload !== null || message.error !== null || !isRecord(ref) ||
      Object.keys(ref).length !== 5 || !Number.isSafeInteger(ref.version) ||
      ref.direction !== direction || !Number.isSafeInteger(ref.length) || ref.length < 0 ||
      typeof ref.reference !== "string" || !ref.reference ||
      typeof ref.admission_generation !== "string" || !ref.admission_generation) {
    return "INVALID_ARGUMENT";
  }
  if (ref.version !== 1 || !allowed) return "NOT_SUPPORTED";
  return ref.admission_generation === generation ? null : "STALE_REFERENCE";
}

export function encodeFrame(message) {
  const data = encode(checkEnvelope(message));
  if (data.length > MAX_FRAME) {
    throw new ProtocolError("信封超过 64 KiB");
  }
  const framed = Buffer.allocUnsafe(4 + data.length);
  framed.writeUInt32BE(data.length);
  framed.set(data, 4);
  return framed;
}

export function decodeEnvelope(data) {
  let message;
  try {
    message = decode(data, {
      allowIndefinite: false,
      allowBigInt: false,
      rejectDuplicateMapKeys: true,
      rejectInvalidUtf8: true,
    });
  } catch (cause) {
    throw new ProtocolError("无法解码 IPC 信封", { cause });
  }
  return checkEnvelope(message);
}

export async function* readFrames(stream) {
  const header = Buffer.alloc(4);
  let target = header;
  let filled = 0;
  for await (const chunk of stream) {
    for (let offset = 0; offset < chunk.length;) {
      const size = Math.min(chunk.length - offset, target.length - filled);
      target.set(chunk.subarray(offset, offset + size), filled);
      filled += size;
      offset += size;
      if (filled !== target.length) continue;

      filled = 0;
      if (target === header) {
        const length = header.readUInt32BE();
        if (length < 1 || length > MAX_FRAME) {
          throw new ProtocolError("无效的 IPC 帧长度");
        }
        target = Buffer.allocUnsafe(length);
      } else {
        yield target;
        target = header;
      }
    }
  }
  if (target !== header || filled !== 0) {
    throw new ProtocolError("IPC 帧已截断");
  }
}

export class Endpoint {
  #closed = false;
  #namedPipe;

  constructor(connection, namedPipe = false) {
    this.#namedPipe = namedPipe;
    this.socket = namedPipe ? connection : new Socket({ fd: connection, readable: true, writable: true });
  }

  static async connectPipe(path) {
    const prefix = "\\\\.\\pipe\\ghrah-";
    if (process.platform !== "win32" || typeof path !== "string" ||
        !path.startsWith(prefix) || !/^[0-9a-f]{32}$/.test(path.slice(prefix.length))) {
      throw new ProtocolError("无效的本地受管命名管道地址");
    }
    const socket = createConnection({ path });
    // 连接等待、读迭代器和写回调分别接收错误，避免交接期间的未处理 error 事件。
    socket.on("error", () => {});
    try {
      await once(socket, "connect");
      return new Endpoint(socket, true);
    } catch (error) {
      socket.destroy();
      throw error;
    }
  }

  async *#chunks() {
    try {
      yield* this.socket;
    } catch (error) {
      // Windows 管道的主动断开可能表现为 read EPIPE。分帧器仍需辨别完整 EOF 和半帧。
      if (!this.#namedPipe || error.code !== "EPIPE" || error.syscall !== "read") throw error;
    }
  }

  async *messages() {
    try {
      for await (const data of readFrames(this.#chunks())) {
        yield decodeEnvelope(data);
      }
    } catch (error) {
      if (!this.#closed) throw error;
    }
  }

  async send(message) {
    const data = encodeFrame(message);
    await new Promise((resolve, reject) => {
      this.socket.write(data, (error) => error ? reject(error) : resolve());
    });
  }

  close() {
    this.#closed = true;
    this.socket.destroy();
  }
}
