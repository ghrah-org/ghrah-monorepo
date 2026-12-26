/** 文档授权只跟随编辑器内容，路径、令牌和文本均不进入桌面协议。 */
type Pickers = Window & {
  showOpenFilePicker?: () => Promise<FileSystemFileHandle[]>;
  showSaveFilePicker?: (options: { suggestedName: string }) => Promise<FileSystemFileHandle>;
  __GHRAH_EDITOR__?: boolean;
  __TAURI_INTERNALS__?: {
    invoke<T>(command: string, args?: Record<string, unknown>): Promise<T>;
  };
};

interface NativeFile { token: string; name: string }

export interface DocumentFile {
  name: string;
  raw: string;
  handle?: FileSystemFileHandle;
  token?: string;
}

const limit = 8 * 1024 * 1024;

export function plainText(raw: string) {
  return raw.replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n");
}

export function serializeText(original: string, text: string) {
  if (original && plainText(original) === text) return original;
  const ending = original.match(/\r\n?|\n/)?.[0] ?? "\n";
  return (original.startsWith("\uFEFF") ? "\uFEFF" : "") + text.replaceAll("\n", ending);
}

async function read(file: File) {
  if (file.size > limit) throw "large";
  const bytes = await file.arrayBuffer();
  let raw: string;
  try {
    raw = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
  } catch {
    throw "invalid";
  }
  if (raw.includes("\0")) throw "invalid";
  return raw;
}

export function localFiles(win: Pickers) {
  const native = win.__GHRAH_EDITOR__ ? win.__TAURI_INTERNALS__ : undefined;
  const inputOnly = !native && !win.showOpenFilePicker;
  const copyOnly = !native && !win.showSaveFilePicker;

  async function open(file?: File): Promise<DocumentFile | undefined> {
    if (file) return { name: file.name, raw: await read(file) };
    if (native) {
      const opened = await native.invoke<(NativeFile & { text: string }) | null>("editor_open");
      if (opened) return { name: opened.name, token: opened.token, raw: opened.text };
    } else {
      const [handle] = await win.showOpenFilePicker!();
      if (handle) return { name: handle.name, handle, raw: await read(await handle.getFile()) };
    }
  }

  async function save(current: DocumentFile | undefined, raw: string, as: boolean): Promise<DocumentFile | undefined> {
    if (raw.includes("\0")) throw "invalid";
    const blob = new Blob([raw], { type: "text/plain;charset=utf-8" });
    if (blob.size > limit) throw "large";
    if (native) {
      const result = await native.invoke<NativeFile | null>("editor_save", {
        token: as ? null : current?.token ?? null, text: raw,
      });
      return result ? { ...result, raw } : undefined;
    }
    const suggestedName = current?.name || "Untitled.txt";
    let handle = as ? undefined : current?.handle;
    if (!handle) {
      if (!win.showSaveFilePicker) {
        const link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = suggestedName;
        link.click();
        win.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
        return;
      }
      handle = await win.showSaveFilePicker({ suggestedName });
    } else if (await read(await handle.getFile()) !== current?.raw) {
      throw "changed";
    }
    const stream = await handle.createWritable();
    try {
      await stream.write(blob);
      await stream.close();
    } catch (error) {
      await stream.abort().catch(() => {});
      throw error;
    }
    return { name: handle.name, handle, raw };
  }

  function release(file?: DocumentFile) {
    if (file?.token) void native?.invoke("editor_release", { token: file.token }).catch(() => {});
  }
  return { inputOnly, copyOnly, open, save, release };
}
