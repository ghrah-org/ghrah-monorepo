import { envelope, isRecord, ProtocolError, referenceError } from "./wire.mjs";

const EFFECTS = ["NO_EFFECT", "EFFECT_OCCURRED", "UNKNOWN"];

export class ProviderFault extends Error {
  constructor(code, message, effect = "UNKNOWN") {
    super(message);
    this.code = code;
    this.effect = effect;
  }
}

export class Provider {
  #endpoint;
  #enrollment;
  #schemes;
  #bound = new Map();
  #pending = new Map();
  #payloads;
  #handlers;

  constructor(endpoint, { enrollment, schemes, payloads, open, invoke, close }) {
    if (!schemes.length || new Set(schemes.map(({ name }) => name)).size !== schemes.length) {
      throw new TypeError("Provider 必须声明不重名的方案");
    }
    this.#endpoint = endpoint;
    this.#enrollment = enrollment;
    this.#schemes = schemes;
    this.#payloads = payloads;
    this.#handlers = { open, invoke, close };
  }

  async serve() {
    const tasks = new Set();
    try {
      for await (const request of this.#endpoint.messages()) {
        if (request.kind !== "request") {
          throw new ProtocolError("Provider 端只能接收请求");
        }
        if (tasks.size >= 64 && request.meta.op !== "cancel") {
          await this.#endpoint.send(envelope("response", request.req_id, {}, null, {
            code: "BUSY", message: "Provider 请求已满",
          }));
          continue;
        }
        const task = this.#answer(request).catch(() => this.#endpoint.close());
        tasks.add(task);
        void task.then(() => tasks.delete(task));
      }
    } finally {
      this.#endpoint.close();
      for (const controller of this.#pending.values()) {
        controller.abort(new ProviderFault("CANCELLED", "Kernel 连接已结束"));
      }
      await Promise.allSettled(tasks);
    }
  }

  async #answer(request) {
    let reply;
    try {
      const [meta, payload = null] = await this.#dispatch(request);
      reply = envelope("response", request.req_id, meta, payload);
    } catch (error) {
      const fault = error instanceof ProviderFault
        ? error
        : new ProviderFault("PROVIDER_ERROR", error instanceof Error ? error.message : String(error));
      reply = envelope("response", request.req_id, { reported_effect: fault.effect }, null, {
        code: fault.code, message: fault.message,
      });
    }
    try {
      await this.#endpoint.send(reply);
    } catch (error) {
      if (!(error instanceof ProtocolError)) throw error;
      await this.#endpoint.send(envelope("response", request.req_id, {
        reported_effect: reply.meta.reported_effect ?? "UNKNOWN",
      }, null, { code: "MESSAGE_TOO_LARGE", message: "Provider 结果超过端点消息上限" }));
    }
  }

  #bind(mapping) {
    const ids = this.#schemes.map(({ name }) => mapping?.[name]);
    if (!isRecord(mapping) || Object.keys(mapping).length !== this.#schemes.length ||
        ids.some((id) => typeof id !== "string" || !id) || new Set(ids).size !== ids.length ||
        (this.#bound.size && ids.some((id, index) => this.#bound.get(id) !== this.#schemes[index]))) {
      throw new ProviderFault("CONTRACT_MISMATCH", "方案绑定不完整或试图更换实例");
    }
    this.#bound = new Map(this.#schemes.map((scheme, index) => [ids[index], scheme]));
    return [{ bound: true }];
  }

  async #dispatch(request) {
    const meta = request.meta;
    if (meta.op === "describe") {
      if (meta.enrollment !== this.#enrollment) {
        throw new ProviderFault("ACCESS_DENIED", "启动注册凭证不匹配");
      }
      return [{ schemes: this.#schemes }];
    }
    if (meta.op === "bind_schemes") return this.#bind(meta.schemes);

    const scheme = this.#bound.get(meta.scheme_id);
    if (!scheme) throw new ProviderFault("NOT_FOUND", "未绑定的方案实例");
    if (meta.op === "cancel") {
      const controller = this.#pending.get(meta.invocation_id);
      controller?.abort(new ProviderFault("CANCELLED", "调用已取消，效果未经核定"));
      return [{ cancel_requested: Boolean(controller) }];
    }
    if (meta.op === "close") {
      await this.#handlers.close?.(meta.scheme_id, meta.provider_object_id);
      return [{ closed: true }];
    }
    if (meta.op !== "open" && meta.op !== "invoke") {
      throw new ProviderFault("NOT_SUPPORTED", "此 Provider 未实现该端口");
    }
    const context = meta.context;
    if (!isRecord(context) || typeof context.principal !== "string" || !context.principal ||
        typeof context.session_id !== "string" || !context.session_id ||
        context.scheme_id !== meta.scheme_id || context.provider_object_id !== meta.provider_object_id) {
      throw new ProviderFault("INVALID_ARGUMENT", "可信上下文与目标不一致");
    }
    if (meta.op === "open") return [await this.#handlers.open(context, meta.path)];
    if (typeof meta.invocation_id !== "string" || !meta.invocation_id ||
        context.invocation_id !== meta.invocation_id || this.#pending.has(meta.invocation_id)) {
      throw new ProviderFault("INVALID_ARGUMENT", "可信调用编号无效");
    }
    if (!scheme.actions.includes(meta.action)) {
      throw new ProviderFault("UNKNOWN_ACTION", "方案未声明该动作", "NO_EFFECT");
    }
    const error = referenceError(request, "request");
    if (error) throw new ProviderFault(error, "请求正文引用无效或未协商", "NO_EFFECT");
    const controller = new AbortController();
    this.#pending.set(meta.invocation_id, controller);
    try {
      const value = this.#payloads.decode(request.opaque_payload);
      const result = await this.#handlers.invoke(context, meta.action, value, controller.signal);
      if (!EFFECTS.includes(result?.effect)) throw new TypeError("缺少有效的 Provider 效果回执");
      return [{ reported_effect: result.effect }, this.#payloads.encode(result.value)];
    } finally {
      this.#pending.delete(meta.invocation_id);
    }
  }
}
