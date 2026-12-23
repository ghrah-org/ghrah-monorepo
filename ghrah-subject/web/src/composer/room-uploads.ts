import { readDraft, writeDraft } from "./draft.ts";
import type { ObserverHost } from "@ghrah/observer-web/host";
import type { Attachment } from "../room/attachment-data.ts";
import { attachmentId, attachmentScope, isAttachment, MAX_ATTACHMENT_BYTES, MAX_ROOM_BLOCKS, object, readPart } from "../room/attachment-data.ts";
import type { ProjectComposerScope, ProjectRoomAddress } from "../room/composer-slot.ts";
import type { ShallowRef } from "vue";
import { reactive, shallowRef } from "vue";

interface UploadItem {
  readonly key: string;
  readonly filename: string;
  file?: File;
  transfer?: AbortController;
  pending?: { readonly id: string; readonly scope: ProjectRoomAddress };
  attachment?: Attachment;
  progress: number;
  status: "uploading" | "failed" | "ready";
  error: string;
}

type Uploads = Map<string, ShallowRef<readonly UploadItem[]>>;
const byHost = new WeakMap<ObserverHost, Uploads>();
const maxFiles = MAX_ROOM_BLOCKS - 1;

function restore(host: ObserverHost, key: string): readonly UploadItem[] {
  try {
    const raw: unknown = JSON.parse(readDraft(host, key) ?? "[]");
    if (!Array.isArray(raw)) return [];
    return raw.filter(isAttachment).slice(0, maxFiles).map((attachment) => reactive({
      key: attachment.attachment_id, attachment, filename: attachment.filename,
      status: "ready", progress: 1, error: "",
    }));
  } catch {
    return [];
  }
}

function codeOf(error: unknown) {
  return object(error) ? error.code : undefined;
}

async function confirmUpload(
  host: ObserverHost, item: UploadItem, file: File, signal: AbortSignal,
): Promise<Attachment | undefined> {
  const pending = item.pending;
  if (!pending) return;
  try {
    const { attachment_id, filename, size, mime } = await readPart(host, pending.scope, pending.id, 0, signal);
    if (size !== file.size || filename !== file.name.trim()) throw new Error("附件与原文件不符");
    return { attachment_id, filename, size, mime };
  } catch (error) {
    if (codeOf(error) !== "NOT_FOUND") throw error;
    return;
  }
}

export function useRoomUploads(host: ObserverHost, scope: ProjectComposerScope, draftKey: string) {
  const key = `${draftKey}:attachments`;
  const address = { projectId: scope.projectId, roomId: scope.roomId };
  const drafts: Uploads = byHost.get(host) ?? new Map();
  byHost.set(host, drafts);
  const items = drafts.get(key) ?? shallowRef<readonly UploadItem[]>(restore(host, key));
  drafts.set(key, items);
  const issue = shallowRef("");

  function ready() {
    return items.value.flatMap((item) => item.attachment ? [item.attachment] : []);
  }

  function save() {
    try { writeDraft(host, key, JSON.stringify(ready())); }
    catch { /* 本窗口仍保留附件草稿。 */ }
  }

  async function upload(item: UploadItem) {
    if (!item.file || item.transfer) return;
    const signal = new AbortController();
    item.transfer = signal;
    item.status = "uploading";
    item.progress = 0;
    item.error = "";
    try {
      const file = item.file;
      // 手动重试也先查原编号。只有明确未找到成品才重新预留。
      let result = await confirmUpload(host, item, file, signal.signal);
      if (!result && !signal.signal.aborted) {
        item.pending = undefined;
        const receipt = await host.request("/api/project-room/attachment-reserve", "POST", {
          signal: signal.signal, body: attachmentScope(address),
        });
        if (!object(receipt) || !attachmentId(receipt.upload_token)) throw new Error("上传令牌无效");
        if (signal.signal.aborted) return;
        const id = receipt.upload_token;
        item.pending = { id, scope: address };
        try {
          const reply = await host.upload(
            `/api/project-room/attachment-upload?upload_token=${id}`, file, {
              signal: signal.signal, onProgress: (ratio) => { item.progress = ratio; },
            },
          );
          if (!isAttachment(reply) || reply.attachment_id !== id || reply.size !== file.size
              || reply.filename !== file.name.trim()) throw new Error("附件上传回执无效");
          result = reply;
        } catch (error) {
          if (signal.signal.aborted) return;
          result = await confirmUpload(host, item, file, signal.signal);
          if (!result) throw error;
        }
      }
      if (!result || signal.signal.aborted) return;
      item.pending = undefined;
      item.attachment = result;
      item.file = undefined;
      item.status = "ready";
      save();
    } catch (error) {
      if (signal.signal.aborted) return;
      item.status = "failed";
      const code = codeOf(error);
      item.error = code === "ROOM_READ_ONLY" || code === "PROJECT_ARCHIVED"
        ? "此 Room 已归档。" : "上传失败，可重试。";
    } finally {
      item.transfer = undefined;
    }
  }

  function add(files: readonly File[]) {
    const errors = [];
    for (const file of files) {
      if (items.value.length >= maxFiles) {
        errors.push(`每条消息最多添加 ${maxFiles} 个附件。`);
        break;
      }
      if (!file.size || file.size > MAX_ATTACHMENT_BYTES) {
        errors.push(`${file.name} 为空或超过 8 MiB。`);
        continue;
      }
      const item = reactive<UploadItem>({
        key: crypto.randomUUID(), file, filename: file.name, progress: 0, status: "uploading", error: "",
      });
      items.value = [...items.value, item];
      drafts.set(key, items);
      void upload(item);
    }
    issue.value = errors.join(" ");
  }

  function remove(keys: readonly string[]) {
    if (!keys.length) return;
    const retain = [];
    for (const item of items.value) {
      if (keys.includes(item.key) || keys.includes(item.attachment?.attachment_id ?? "")) item.transfer?.abort();
      else retain.push(item);
    }
    items.value = retain;
    save();
  }

  return { items, issue, ready, add, remove, upload };
}
