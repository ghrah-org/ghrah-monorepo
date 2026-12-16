import { defineComponent, h, onBeforeUnmount, onMounted, ref } from "vue";
import { t } from "./locale.ts";

/** 只在实际画布内换算坐标。拖动越界时仍允许松开已捕获的按钮。 */
export function sourcePoint(rect: Pick<DOMRect, "left" | "top" | "width" | "height">,
  width: number, height: number, clientX: number, clientY: number) {
  if (rect.width <= 0 || rect.height <= 0) return null;
  const x = Math.floor((clientX - rect.left) * width / rect.width);
  const y = Math.floor((clientY - rect.top) * height / rect.height);
  return x >= 0 && y >= 0 && x < width && y < height ? [x, y] : null;
}

/** 一个组件只持有一扇窗的一次映射。解码完成后复核当前连接再绘制。 */
export const Display = defineComponent({
  props: {
    token: { type: String, required: true },
    title: { type: String, required: true },
    notice: String,
  },
  setup(props) {
    const canvas = ref<HTMLCanvasElement>();
    const live = ref(false);
    const failed = ref(false);
    let socket: WebSocket | undefined;
    let generation = 0;
    let pointer: number | undefined;

    function send(...event: (string | number)[]) {
      if (live.value && socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify([generation, ...event]));
    }
    function release() {
      if (pointer !== undefined && canvas.value?.hasPointerCapture(pointer)) canvas.value.releasePointerCapture(pointer);
      pointer = undefined;
      send("release");
    }
    function disconnect() {
      release();
      live.value = false;
      socket?.close();
      socket = undefined;
    }
    async function draw(ws: WebSocket, data: ArrayBuffer) {
      try {
        const header = new DataView(data);
        const next = header.getUint32(0);
        const width = header.getUint16(4);
        const height = header.getUint16(6);
        if (!width || !height || !next || data.byteLength <= 8) throw Error();
        const bitmap = await createImageBitmap(new Blob([new Uint8Array(data, 8)], { type: "image/jpeg" }));
        try {
          const c = canvas.value;
          if (ws !== socket || !c || ws.readyState !== WebSocket.OPEN) return;
          if (bitmap.width !== width || bitmap.height !== height) throw Error();
          if (generation !== next || !live.value) {
            c.width = width;
            c.height = height;
            c.style.width = "min(100cqw, " + (100 * width / height) + "cqh)";
          }
          c.getContext("2d", { alpha: false })!.drawImage(bitmap, 0, 0);
          generation = next;
          live.value = true;
          send("ready");
        } finally {
          bitmap.close();
        }
      } catch {
        if (socket === ws) {
          failed.value = true;
          disconnect();
        }
      }
    }
    function connect() {
      if (document.hidden || socket) return;
      failed.value = false;
      const url = new URL("/observer/display/v1", location.href);
      url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
      const ws = new WebSocket(url);
      socket = ws;
      ws.binaryType = "arraybuffer";
      ws.onopen = () => { if (socket === ws) ws.send(props.token); };
      ws.onmessage = event => { if (socket === ws) void draw(ws, event.data); };
      ws.onclose = () => {
        if (socket === ws) {
          failed.value = true;
          disconnect();
        }
      };
    }
    function visibility() {
      if (document.hidden) disconnect();
      else connect();
    }
    onMounted(() => {
      connect();
      window.addEventListener("blur", release);
      document.addEventListener("visibilitychange", visibility);
    });
    onBeforeUnmount(() => {
      disconnect();
      window.removeEventListener("blur", release);
      document.removeEventListener("visibilitychange", visibility);
    });

    function move(e: MouseEvent) {
      const c = canvas.value!;
      const point = sourcePoint(c.getBoundingClientRect(), c.width, c.height, e.clientX, e.clientY);
      if (!point || !live.value) return false;
      send("move", ...point);
      return true;
    }
    function button(e: PointerEvent, down: boolean) {
      if (e.button < 0 || e.button > 2 || !e.isPrimary) return;
      e.preventDefault();
      const inside = move(e);
      if (down) {
        if (!inside) return;
        canvas.value!.focus({ preventScroll: true });
        canvas.value!.setPointerCapture(e.pointerId);
        pointer = e.pointerId;
      } else if (pointer !== e.pointerId) return;
      send("button", e.button, down ? 1 : 0);
      if (!down) pointer = undefined;
    }
    function key(e: KeyboardEvent, down: boolean) {
      if (e.metaKey || !e.code || !live.value) return;
      e.preventDefault();
      e.stopPropagation();
      send("key", e.code, down ? 1 : 0);
    }
    return () => h("div", { class: "obs-display" }, [
      h("div", { class: "obs-screen" }, [
        h("canvas", {
          ref: canvas, hidden: !live.value, tabindex: 0, "aria-label": props.title,
          onContextmenu: (e: Event) => e.preventDefault(),
          onAuxclick: (e: Event) => e.preventDefault(),
          onPointermove: (e: PointerEvent) => { if (e.isPrimary && (pointer !== undefined || document.activeElement === canvas.value)) move(e); },
          onPointerdown: (e: PointerEvent) => button(e, true),
          onPointerup: (e: PointerEvent) => button(e, false),
          onPointercancel: release, onBlur: release,
          onKeydown: (e: KeyboardEvent) => key(e, true), onKeyup: (e: KeyboardEvent) => key(e, false),
          onWheel: (e: WheelEvent) => {
            e.preventDefault();
            if (!e.deltaY || !move(e)) return;
            canvas.value!.focus({ preventScroll: true });
            const code = e.deltaY < 0 ? 3 : 4;
            send("button", code, 1);
            send("button", code, 0);
          },
        }),
        !live.value && h("div", { class: "obs-native", role: "status" }, failed.value
          ? [t.displayLost, h("button", { onClick: connect }, t.retry)] : [t.loading]),
      ]),
      h("footer", { role: "status" }, props.notice || t.temporaryDisplay),
    ]);
  },
});
