import { Socket } from "node:net";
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

  constructor(fd) {
    this.socket = new Socket({ fd, readable: true, writable: true });
  }

  async *messages() {
    try {
      for await (const data of readFrames(this.socket)) {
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
