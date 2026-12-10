// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import {
  useChatStore,
  useConnectionStore,
  useRoomsStore,
  useTranscriptStore,
} from "@ghrah/observer-core";
import type { RoomInfoPayload, TranscriptDeliveryView, TranscriptEntryView } from "@ghrah/protocol";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const roomSendMock = vi.fn();
const refreshRoomMock = vi.fn();
const loadOlderMock = vi.fn();
const archiveRoomHistoryMock = vi.fn();
const rememberRoomHistoryMock = vi.fn();
vi.mock("@/composables/useObserver", () => ({
  useObserver: () => ({
    roomSend: roomSendMock,
    refreshRoom: refreshRoomMock,
    loadOlder: loadOlderMock,
    archiveRoomHistory: archiveRoomHistoryMock,
    rememberRoomHistory: rememberRoomHistoryMock,
  }),
}));

import ChatPanel from "./chat-panel.vue";

function room(id: string, name: string, agents: string[] = []): RoomInfoPayload {
  return {
    room_id: id,
    project_id: "p1",
    name,
    status: "active",
    members: agents.map((a) => ({
      subject: a,
      subject_type: "agent" as const,
      subject_name: `Name-${a}`,
      joined_at: "",
    })),
    seq_watermark: 0,
    version: 1,
    created_at: "",
    updated_at: "",
    archived_at: null,
  };
}

function logEntry(
  roomId: string,
  seq: number,
  author: string,
  authorType: "agent" | "human",
  message: string,
  data: {
    targets?: string[];
    ability?: string;
    content_blocks?: TranscriptEntryView["content_blocks"];
    deliveries?: Partial<TranscriptDeliveryView>[];
  } = {},
): TranscriptEntryView {
  return {
    entry_id: `${roomId}-${seq}`,
    seq,
    author,
    author_type: authorType,
    timestamp: 1767225600,
    content: message,
    message_id: null,
    targets: data.targets ?? [],
    ability: data.ability ?? null,
    content_blocks: data.content_blocks ?? null,
    deliveries: (data.deliveries ?? []).map((delivery) => ({
      delivery_id: "d",
      message_id: "m",
      recipient_id: "agent-1",
      state: "processing",
      error: null,
      blocked_reason: null,
      turn_id: null,
      delivery_policy: "queue",
      display_state: delivery.state ?? "processing",
      queue_position: 0,
      queue_reason: null,
      cancelable: false,
      injection_step: null,
      ...delivery,
    })),
    turn_id: null,
    insert_before_turn_id: null,
    injection_step: null,
    node_id: null,
    human_state: data.deliveries?.some((d) => d.state === "failed") ? "failed" : null,
  };
}

function setup() {
  const rooms = useRoomsStore();
  rooms.replaceProjectRooms("p1", [room("r1", "arch"), room("r2", "frontend")], "active");
  const chat = useChatStore();
  const connection = useConnectionStore();
  connection.setConnected();
  return { rooms, chat, connection };
}

function applyTranscript(
  roomId: string,
  entries: TranscriptEntryView[],
  incremental = false,
  beforeSeq: number | null = null,
) {
  const target = { projectId: "p1", roomId };
  const transcript = useTranscriptStore();
  const state = transcript.enterRoom(target);
  const seq = entries.at(-1)?.seq ?? 0;
  transcript.applyPage(
    state,
    {
      project_id: target.projectId,
      room_id: roomId,
      entries,
      turns: [],
      next_before_seq: beforeSeq,
      next_since_seq: seq,
      latest_seq: seq,
      has_more: beforeSeq !== null,
      read_at: "",
    },
    incremental ? "incremental" : "initial",
  );
  for (const entry of entries) useChatStore().onTranscriptEntry(target, entry);
}

function publishTranscriptEntry(
  seq: number,
  content: string,
  overrides: Partial<TranscriptEntryView> = {},
) {
  applyTranscript("r1", [{ ...logEntry("r1", seq, "user", "human", content), ...overrides }], true);
}

function mountPanel(roomId = "r1") {
  return mount(ChatPanel, { props: { projectId: "p1", roomId } });
}

// happy-dom 无真实布局（scrollHeight 恒 0），模拟贴底/上翻视口
function mockViewport(el: HTMLElement, scrollHeight: number, clientHeight: number, top: number) {
  let scrollTop = top;
  Object.defineProperty(el, "scrollHeight", { configurable: true, get: () => scrollHeight });
  Object.defineProperty(el, "clientHeight", { configurable: true, get: () => clientHeight });
  Object.defineProperty(el, "scrollTop", {
    configurable: true,
    get: () => scrollTop,
    set: (v: number) => {
      scrollTop = v;
    },
  });
}

describe("ChatPanel", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    roomSendMock.mockReset();
    loadOlderMock.mockReset();
    archiveRoomHistoryMock.mockReset();
  });

  it("offers a retry for the same history cursor and marks the beginning", async () => {
    setup();
    const tail = logEntry("r1", 2, "user", "human", "Tail");
    applyTranscript("r1", [tail], false, 2);
    loadOlderMock.mockRejectedValueOnce(new Error("unavailable"));
    const wrapper = mountPanel();
    const pager = () => wrapper.get(".room-history-pager");
    await pager().get("button").trigger("click");
    expect(pager().get('[role="alert"]').text()).toBe("Could not load earlier messages.");
    expect(wrapper.text()).toContain("Tail");
    loadOlderMock.mockImplementationOnce(async () => {
      applyTranscript("r1", [logEntry("r1", 1, "user", "human", "Older"), tail]);
    });
    await pager().get("button").trigger("click");
    expect(loadOlderMock.mock.calls).toEqual([
      [{ projectId: "p1", roomId: "r1" }],
      [{ projectId: "p1", roomId: "r1" }],
    ]);
    expect(pager().text()).toContain("Start of Room history");
    expect(wrapper.text()).toContain("Older");
  });

  it("loads archived history only after an explicit click", async () => {
    setup();
    applyTranscript("r1", [logEntry("r1", 11, "user", "human", "Recent")], false, 11);
    const target = { projectId: "p1", roomId: "r1" };
    useTranscriptStore().room(target)!.archiveThroughSeq = 10;
    const wrapper = mountPanel();
    const container = wrapper.get("[data-room-scroll]");
    const el = container.element as HTMLElement;
    mockViewport(el, 1000, 200, 300);
    await container.trigger("scroll");
    el.scrollTop = 50;
    await container.trigger("scroll");
    expect(loadOlderMock).not.toHaveBeenCalled();

    const more = wrapper.get(".room-history-pager button");
    expect(more.text()).toBe("Load more archived messages");
    await more.trigger("click");
    expect(loadOlderMock).toHaveBeenCalledExactlyOnceWith(target);

    archiveRoomHistoryMock.mockResolvedValueOnce(true);
    const archive = wrapper
      .findAll("button")
      .find((button) => button.text() === "Archive older messages");
    expect(archive).toBeDefined();
    await archive!.trigger("click");
    expect(archiveRoomHistoryMock).toHaveBeenCalledExactlyOnceWith(target);
    expect(wrapper.text()).toContain("Older history archived.");
    wrapper.unmount();
  });

  it("shows empty state when room does not exist", () => {
    setup();
    const wrapper = mountPanel("missing");
    expect(wrapper.text()).toContain("Select a room to start chatting");
  });

  it("shows room name in header", async () => {
    setup();
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    expect(wrapper.find("h3").text()).toContain("arch");
  });

  it("会话头一行展示成员数、消息数与连接状态", async () => {
    const { rooms } = setup();
    rooms.replaceProjectRooms("p1", [room("r1", "arch", ["frontend"])], "active");
    applyTranscript("r1", [logEntry("r1", 1, "architect", "agent", "history")]);
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    expect(wrapper.find(".room-header-title").text()).toBe("arch");
    const meta = wrapper.find(".room-header-meta").text();
    expect(meta).toContain("1 members");
    expect(meta).toContain("1 messages");
    expect(meta).toContain("Connected");
  });

  it("详情抽屉展示诊断与成员，Esc 关闭", async () => {
    const { rooms } = setup();
    rooms.replaceProjectRooms("p1", [room("r1", "arch", ["frontend"])], "active");
    applyTranscript("r1", [
      logEntry("r1", 1, "user", "human", "question", {
        deliveries: [
          { delivery_id: "d1", recipient_id: "frontend", state: "failed", error: "boom" },
        ],
      }),
    ]);
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false);
    const open = wrapper.findAll("button").find((button) => button.text() === "Details");
    await open!.trigger("click");
    const dialog = wrapper.find('[role="dialog"]');
    expect(dialog.exists()).toBe(true);
    expect(dialog.text()).toContain("boom");
    expect(dialog.text()).toContain("Name-frontend");
    await dialog.trigger("keydown", { key: "Escape" });
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false);
  });

  it("renders entries of the target room only", async () => {
    setup();
    applyTranscript("r1", [
      logEntry("r1", 1, "architect", "agent", "hello from agent"),
      logEntry("r1", 2, "user", "human", "hello from human"),
    ]);
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    const entries = wrapper.findAll("[data-room-item]");
    expect(entries).toHaveLength(2);
    expect(entries[0].classes()).toContain("entry-agent");
    expect(entries[0].text()).toContain("hello from agent");
    expect(entries[1].classes()).toContain("entry-human--right");
    expect(entries[1].text()).toContain("hello from human");
  });

  it("transcript 的 end_task 经镜像保留旧页面结束标记", async () => {
    setup();
    publishTranscriptEntry(1, "开始梳理", {
      author: "architect",
      author_type: "agent",
      ability: "conversation",
    });
    publishTranscriptEntry(2, "梳理完成", {
      author: "architect",
      author_type: "agent",
      ability: "end_task",
    });
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    const entries = wrapper.findAll("[data-room-item]");
    expect(entries).toHaveLength(2);
    expect(entries[0].classes()).toContain("entry-agent");
    expect(entries[1].attributes("data-ability")).toBe("end_task");
    expect(entries[1].text()).toContain("梳理完成");
    expect(entries[1].find(".entry-meta").text()).toContain("Final reply");
  });

  it("merges pending entries of the target room only", async () => {
    const { chat } = setup();
    applyTranscript("r1", [logEntry("r1", 1, "architect", "agent", "history")]);
    chat.addPendingEntry({
      projectId: "p1",
      to: "r1",
      content: "pending-r1",
      agentName: "",
      roomId: "r1",
    });
    chat.addPendingEntry({
      projectId: "p1",
      to: "r2",
      content: "pending-r2",
      agentName: "",
      roomId: "r2",
    });
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    const entries = wrapper.findAll("[data-room-item]");
    expect(entries).toHaveLength(2);
    expect(wrapper.text()).toContain("history");
    expect(wrapper.text()).toContain("pending-r1");
    expect(wrapper.text()).not.toContain("pending-r2");
    expect(entries[1].attributes("data-pending")).toBeDefined();
  });

  it("handleSend calls roomSend and adds pending entry", async () => {
    const { chat } = setup();
    applyTranscript("r1", [logEntry("r1", 1, "architect", "agent", "history")]);
    roomSendMock.mockResolvedValueOnce({ success: true });
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    await wrapper.find("textarea").setValue("hello room");
    await wrapper.find("form").trigger("submit");
    const pending = chat
      .pendingOf({ projectId: "p1", roomId: "r1" })
      .find((e) => e.content === "hello room");
    expect(roomSendMock).toHaveBeenCalledWith(
      { projectId: "p1", roomId: "r1" },
      pending?.clientSeq,
      "hello room",
      [],
      [],
      { requestId: expect.any(String), deliveryPolicy: "queue" },
    );
    expect(pending?.roomId).toBe("r1");
    expect(pending?.pending).toBe(true);
  });

  it("replays an unacknowledged injection request with the same ID and payload", async () => {
    const { chat } = setup();
    roomSendMock.mockRejectedValueOnce(new Error("connection lost")).mockResolvedValueOnce({
      success: true,
    });
    const wrapper = mountPanel();
    const policy = wrapper.get('select[aria-label="Delivery policy"]');
    await policy.setValue("inject");
    await wrapper.get("textarea").setValue("Insert this once");
    await wrapper.get("form").trigger("submit");
    expect((policy.element as HTMLSelectElement).value).toBe("queue");
    expect(roomSendMock.mock.calls[0]?.[5]).toEqual({
      requestId: expect.any(String),
      deliveryPolicy: "inject",
    });
    const retry = wrapper.findAll("button").find((button) => button.text() === "Retry sending");
    expect(retry).toBeDefined();
    await retry!.trigger("click");
    expect(roomSendMock).toHaveBeenCalledTimes(2);
    expect(roomSendMock.mock.calls[1]).toEqual(roomSendMock.mock.calls[0]);

    const target = { projectId: "p1", roomId: "r1" };
    const [pending] = chat.pendingOf(target);
    chat.attachServerEntryId(target, pending.clientSeq, "r1-1");
    publishTranscriptEntry(1, "Insert this once");
    await wrapper.vm.$nextTick();
    expect(wrapper.findAll("[data-room-item]")).toHaveLength(1);
    expect(wrapper.text()).not.toContain("Retry sending");
  });

  it("pending entry is removed when echo arrives and history shows instead", async () => {
    const { chat } = setup();
    publishTranscriptEntry(1, "history", { author: "architect", author_type: "agent" });
    roomSendMock.mockResolvedValueOnce({ success: true });
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    await wrapper.find("textarea").setValue("echo me");
    await wrapper.find("form").trigger("submit");
    expect(wrapper.text()).toContain("echo me");
    const target = { projectId: "p1", roomId: "r1" };
    const [pending] = chat.pendingOf(target);
    chat.attachServerEntryId(target, pending.clientSeq, "r1-2");
    publishTranscriptEntry(2, "echo me");
    await wrapper.vm.$nextTick();
    expect(chat.allEntries.find((e) => e.content === "echo me")).toBeUndefined();
    const entries = wrapper.findAll("[data-room-item]");
    expect(entries).toHaveLength(2);
    expect(entries[1].classes()).toContain("entry-human--right");
    expect(entries[1].attributes("data-pending")).toBeUndefined();
  });

  it("marks pending error when roomSend returns null", async () => {
    const { chat } = setup();
    applyTranscript("r1", [logEntry("r1", 1, "architect", "agent", "history")]);
    roomSendMock.mockResolvedValueOnce(null);
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    await wrapper.find("textarea").setValue("boom");
    await wrapper.find("form").trigger("submit");
    await vi.waitFor(() => {
      expect(chat.allEntries.some((e) => e.error)).toBe(true);
    });
    const e = chat.allEntries.find((x) => x.error);
    expect(e?.error).toContain("Send failed");
    expect(e?.roomId).toBe("r1");
    await wrapper.vm.$nextTick();
    expect(wrapper.find(".send-error").exists()).toBe(true);
  });

  it("targeted send: 目标下拉选择后 roomSend 携带非空 targets", async () => {
    const { rooms } = setup();
    rooms.replaceProjectRooms("p1", [room("r1", "arch", ["frontend", "backend"])], "active");
    applyTranscript("r1", [logEntry("r1", 1, "architect", "agent", "history")]);
    roomSendMock.mockResolvedValueOnce({ success: true });
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    // 默认选中第一个 agent；再从下拉勾选 backend。
    await wrapper.find(".chat-target-trigger").trigger("click");
    const options = wrapper.findAll(".chat-target-option");
    await options[1].find('input[type="checkbox"]').trigger("change");
    await wrapper.find("textarea").setValue("please review");
    await wrapper.find("form").trigger("submit");
    expect(roomSendMock).toHaveBeenCalledWith(
      { projectId: "p1", roomId: "r1" },
      expect.any(Number),
      "please review",
      ["frontend", "backend"],
      [],
      { requestId: expect.any(String), deliveryPolicy: "queue" },
    );
  });

  it("entry 带 targets 时 header 显示定向标记", async () => {
    setup();
    applyTranscript("r1", [
      logEntry("r1", 1, "architect", "agent", "targeted msg", { targets: ["frontend"] }),
      logEntry("r1", 2, "architect", "agent", "broadcast msg"),
    ]);
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    const headers = wrapper.findAll("[data-room-item]");
    expect(headers[0].text()).toContain("@frontend");
    expect(headers[1].text()).not.toContain("→");
  });

  it("author/targets 为稳定 ID 时 header 解析为成员显示名", async () => {
    const { rooms } = setup();
    rooms.replaceProjectRooms(
      "p1",
      [room("r1", "arch", ["447c4313e38242fb8e173bcb68e183ea", "b2a1"])],
      "active",
    );
    applyTranscript("r1", [
      logEntry("r1", 1, "447c4313e38242fb8e173bcb68e183ea", "agent", "reply", {
        targets: ["b2a1"],
      }),
      logEntry("r1", 2, "user", "human", "ask", {
        targets: ["447c4313e38242fb8e173bcb68e183ea"],
      }),
    ]);
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    const headers = wrapper.findAll("[data-room-item]");
    expect(headers[0].text()).toContain("@Name-b2a1");
    expect(headers[1].text()).toContain("@Name-447c4313e38242fb8e173bcb68e183ea");
    expect(headers[1].text()).not.toContain("@447c4313e38242fb8e173bcb68e183ea→");
  });

  it("does not send when input is empty", async () => {
    setup();
    applyTranscript("r1", [logEntry("r1", 1, "architect", "agent", "history")]);
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    await wrapper.find("form").trigger("submit");
    expect(roomSendMock).not.toHaveBeenCalled();
  });

  it("无块回退分支走 Markdown 渲染", async () => {
    setup();
    applyTranscript("r1", [logEntry("r1", 1, "architect", "agent", "**bold** log entry")]);
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    const body = wrapper.find("[data-room-item] .markdown-body");
    expect(body.exists()).toBe(true);
    expect(body.html()).toContain("<strong>bold</strong>");
  });

  it("贴底时新消息自动滚底，上翻时不打断", async () => {
    setup();
    applyTranscript("r1", [logEntry("r1", 1, "architect", "agent", "first")]);
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    const container = wrapper.find(".flex-1.overflow-y-auto");
    expect(container.exists()).toBe(true);
    const el = container.element as HTMLElement;

    // 贴底视口：追加消息 → sticky 生效，scrollToBottom 落到 scrollHeight
    mockViewport(el, 1000, 200, 800);
    await container.trigger("scroll");
    applyTranscript("r1", [logEntry("r1", 2, "architect", "agent", "second")], true);
    await wrapper.vm.$nextTick();
    await wrapper.vm.$nextTick();
    expect(el.scrollTop).toBe(1000);

    // 上翻浏览历史：追加消息 → 位置不被强制滚底
    mockViewport(el, 2000, 200, 300);
    await container.trigger("scroll");
    applyTranscript("r1", [logEntry("r1", 3, "architect", "agent", "third")], true);
    await wrapper.vm.$nextTick();
    await wrapper.vm.$nextTick();
    expect(el.scrollTop).toBe(300);
    wrapper.unmount();
  });

  it("发送图片：roomSend 携带 blocks，pending 立即渲染图片", async () => {
    const { chat } = setup();
    applyTranscript("r1", [logEntry("r1", 1, "architect", "agent", "history")]);
    roomSendMock.mockResolvedValueOnce({ success: true });
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    const file = new File([Uint8Array.from([1, 2, 3])], "shot.png", { type: "image/png" });
    const input = wrapper.find('input[type="file"]').element as HTMLInputElement;
    Object.defineProperty(input, "files", { configurable: true, value: [file] });
    await wrapper.find('input[type="file"]').trigger("change");
    await vi.waitFor(() => expect(wrapper.find(".attachment-chip").exists()).toBe(true));
    await wrapper.find("form").trigger("submit");
    const blocks = [{ type: "image", base64: "AQID", mime_type: "image/png" }];
    expect(roomSendMock).toHaveBeenCalledWith(
      { projectId: "p1", roomId: "r1" },
      expect.any(Number),
      "",
      [],
      blocks,
      { requestId: expect.any(String), deliveryPolicy: "queue" },
    );
    const pending = chat.allEntries.find((entry) => entry.pending);
    expect(pending?.blocks).toEqual(blocks);
    await wrapper.vm.$nextTick();
    expect(wrapper.find("[data-room-item] img").exists()).toBe(true);
  });

  it("旧核未回显图片时给出块丢失提示", async () => {
    const { chat } = setup();
    publishTranscriptEntry(1, "history", { author: "architect", author_type: "agent" });
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    const pending = chat.addPendingEntry({
      projectId: "p1",
      to: "r1",
      content: "",
      agentName: "",
      roomId: "r1",
      blocks: [{ type: "image", base64: "AQID", mime_type: "image/png" }],
    });
    await wrapper.vm.$nextTick();
    chat.attachServerEntryId({ projectId: "p1", roomId: "r1" }, pending.clientSeq, "r1-2");
    publishTranscriptEntry(2, "");
    await wrapper.vm.$nextTick();
    expect(wrapper.text()).toContain("did not echo the attached media");
  });

  it("渲染 video 块：attachment_id → <video src=附件 URL> + 封面帧", async () => {
    setup();
    applyTranscript("r1", [
      logEntry("r1", 1, "user", "human", "", {
        content_blocks: [
          {
            type: "video",
            attachment_id: "att-v1",
            mime_type: "video/mp4",
            filename: "clip.mp4",
            duration_s: 5,
            width: 640,
            height: 360,
            frames: [{ type: "image", base64: "RlJBTUU=", mime_type: "image/jpeg" }],
          },
        ],
      }),
    ]);
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    const video = wrapper.find("video");
    expect(video.exists()).toBe(true);
    expect(video.attributes("src")).toContain("/api/v1/projects/p1/attachments/att-v1");
    expect(video.attributes("poster")).toContain("data:image/jpeg;base64,RlJBTUU=");
    expect(video.attributes("controls")).toBeDefined();
  });

  it("video 块缺 attachment_id/url 时回退封面帧并明确提示", async () => {
    setup();
    applyTranscript("r1", [
      logEntry("r1", 1, "user", "human", "", {
        content_blocks: [
          {
            type: "video",
            mime_type: "video/mp4",
            filename: "clip.mp4",
            duration_s: 5,
            frames: [{ type: "image", base64: "RlJBTUU=", mime_type: "image/jpeg" }],
          },
        ],
      }),
    ]);
    const wrapper = mountPanel("r1");
    await wrapper.vm.$nextTick();
    expect(wrapper.find("video").exists()).toBe(false);
    const img = wrapper.find(".block-video-fallback img");
    expect(img.exists()).toBe(true);
    expect(img.attributes("src")).toContain("data:image/jpeg;base64,RlJBTUU=");
    expect(wrapper.text()).toContain("Video unavailable");
  });
});

it("shows authoritative delivery failure", async () => {
  vi.useFakeTimers();
  try {
    setup();
    applyTranscript("r1", [
      logEntry("r1", 1, "user", "human", "question", {
        deliveries: [
          {
            delivery_id: "d1",
            recipient_id: "a1",
            state: "failed",
            error: "model_configuration_invalid",
          },
        ],
      }),
    ]);
    const w = mountPanel();
    expect(w.get(".human-state").text()).toContain("model_configuration_invalid");
    const open = w.findAll("button").find((button) => button.text() === "Details");
    expect(open).toBeTruthy();
    await open!.trigger("click");
    expect(w.text()).toContain("model_configuration_invalid");
    expect(w.text()).toContain("Failed");
    w.unmount();
  } finally {
    vi.useRealTimers();
  }
});

it("refreshes the scoped Room from the drawer and surfaces errors without component polling", async () => {
  vi.useFakeTimers();
  refreshRoomMock.mockReset().mockRejectedValueOnce(new Error("transcript unavailable"));
  try {
    setup();
    applyTranscript("r1", [
      logEntry("r1", 1, "user", "human", "question", {
        deliveries: [{ delivery_id: "d", recipient_id: "a", state: "processing" }],
      }),
    ]);
    const w = mountPanel();
    await vi.advanceTimersByTimeAsync(3000);
    expect(refreshRoomMock).not.toHaveBeenCalled();
    await w
      .findAll("button")
      .find((button) => button.text() === "Details")!
      .trigger("click");
    await w
      .findAll("button")
      .find((button) => button.text() === "Refresh delivery status")!
      .trigger("click");
    await vi.advanceTimersByTimeAsync(0);
    expect(refreshRoomMock).toHaveBeenCalledWith({ projectId: "p1", roomId: "r1" });
    expect(w.text()).toContain("transcript unavailable");
    w.unmount();
    await vi.advanceTimersByTimeAsync(6000);
    expect(refreshRoomMock).toHaveBeenCalledOnce();
  } finally {
    vi.useRealTimers();
  }
});
