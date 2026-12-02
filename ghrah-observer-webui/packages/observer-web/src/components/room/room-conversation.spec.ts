// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import {
  useChatStore,
  useHitlStore,
  useRoomsStore,
  useTranscriptStore,
} from "@ghrah/observer-core";
import { ActionNodeSchema, HITLRequestPayloadSchema, RoomInfoPayloadSchema } from "@ghrah/protocol";
import type { TranscriptEntryView, TurnCardView } from "@ghrah/protocol";
import { enableAutoUnmount, flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { setRoomAlign } from "@/composables/useRoomAlign";
import { delivery, entry, turn } from "@/test/turn-card-fixtures";
import ConfirmDialog from "@/components/ui/confirm-dialog.vue";
import RoomConversation from "./room-conversation.vue";

const mocks = vi.hoisted(() => ({
  loadTurnDetail: vi.fn(),
  checkRoomDeliveryRetry: vi.fn(),
  changeRoomDelivery: vi.fn(),
  turnAbort: vi.fn(),
  refreshRoom: vi.fn(),
  loadRecoveryBranch: vi.fn(),
}));
const {
  loadTurnDetail,
  checkRoomDeliveryRetry,
  changeRoomDelivery,
  turnAbort,
  refreshRoom,
  loadRecoveryBranch,
} = mocks;
vi.mock("@/composables/useObserver", () => ({
  useObserver: () => mocks,
}));
const target = { projectId: "project", roomId: "room" };

enableAutoUnmount(afterEach);
beforeEach(() => {
  setActivePinia(createPinia());
  loadTurnDetail.mockReset();
  checkRoomDeliveryRetry.mockReset();
  changeRoomDelivery.mockReset();
  turnAbort.mockReset();
  refreshRoom.mockReset();
  loadRecoveryBranch.mockReset();
  sessionStorage.clear();
  setRoomAlign("self-right");
  useChatStore().setCurrentAuthor("Ada");
  useRoomsStore().onRoomCreated({
    room: RoomInfoPayloadSchema.parse({
      room_id: target.roomId,
      project_id: target.projectId,
      name: "Room",
      members: [
        { subject: "agent-1", subject_type: "agent", subject_name: "Coder", joined_at: "" },
      ],
    }),
  });
});

function hydrate(entries: TranscriptEntryView[], turns: TurnCardView[]) {
  const store = useTranscriptStore();
  const state = store.enterRoom(target);
  store.applyPage(
    state,
    {
      project_id: target.projectId,
      room_id: target.roomId,
      entries,
      turns,
      next_before_seq: null,
      next_since_seq: null,
      latest_seq: entries.length,
      has_more: false,
      read_at: "",
    },
    "initial",
  );
  return { store, state };
}

it("keeps the turn card when its opener is loaded from an older page and supports keyboard navigation", async () => {
  const current = turn({ status: "closed", opener_entry_id: null });
  const reply = entry({
    entry_id: "reply",
    message_id: "reply-message",
    seq: 2,
    author_type: "agent",
    author: current.agent_name,
    turn_id: current.turn_id,
    ability: "end_task",
    content: "Persisted reply",
  });
  const { store, state } = hydrate(
    [reply, entry({ entry_id: "later", message_id: "later", seq: 3 })],
    [current],
  );
  const wrapper = mount(RoomConversation, { props: target, attachTo: document.body });
  const card = wrapper.get(".turn-card");
  expect(card.get(".tc-last").text()).toBe("Persisted reply");
  const older = entry({ content: "The earlier opener" });
  store.applyPage(
    state,
    {
      project_id: target.projectId,
      room_id: target.roomId,
      entries: [older],
      turns: [{ ...current, opener_entry_id: older.entry_id }],
      next_before_seq: null,
      next_since_seq: null,
      latest_seq: 3,
      has_more: false,
      read_at: "",
    },
    "older",
  );
  await wrapper.vm.$nextTick();
  expect(wrapper.get(".turn-card").element).toBe(card.element);
  expect(
    wrapper.findAll("[data-room-item]").map((item) => item.attributes("data-entry-id")),
  ).toEqual([older.entry_id, undefined, "later"]);
  expect(wrapper.findAll(".tc-last").map((item) => item.text())).toEqual(["Persisted reply"]);
  const index = wrapper.get('select[aria-label="Jump to turn"]');
  expect(index.text()).toContain("The earlier opener");
  await index.setValue(current.turn_id);
  await wrapper.vm.$nextTick();
  expect(document.activeElement).toBe(card.get(".tc-toggle").element);
});

it("confirms and aborts only the card's turn, then opens the persisted recovery branch", async () => {
  const active = turn({ status: "open" });
  hydrate([entry()], [active]);
  const wrapper = mount(RoomConversation, { props: { ...target, canSend: true } });
  const card = wrapper.get(".turn-card").element;
  const button = () => wrapper.get(".tc-abort-button");
  const selectConfirm = () => wrapper.getComponent(ConfirmDialog);
  const aborted = { ...active, status: "aborted", recovery_branch_id: "recovery-branch" };
  let finishAbort: (result: unknown) => void = () => undefined;
  turnAbort.mockReturnValue(
    new Promise((resolve) => {
      finishAbort = resolve;
    }),
  );
  refreshRoom.mockImplementation(async () => {
    hydrate([entry()], [aborted]);
  });
  loadRecoveryBranch.mockResolvedValue(true);

  await button().trigger("click");
  expect(selectConfirm().props("message")).toContain("Changes already made");
  selectConfirm().vm.$emit("cancel");
  await wrapper.vm.$nextTick();
  expect(turnAbort).not.toHaveBeenCalled();
  await button().trigger("click");
  const modal = selectConfirm();
  modal.vm.$emit("confirm");
  modal.vm.$emit("confirm");
  await wrapper.vm.$nextTick();
  expect(button().attributes("disabled")).toBeDefined();
  expect(turnAbort).toHaveBeenCalledExactlyOnceWith(
    { projectId: target.projectId, agentId: active.agent_name, agentName: "Coder" },
    { turnId: active.turn_id, sessionId: active.session_id },
  );
  expect(wrapper.get(".turn-card").attributes("data-status")).toBe("open");

  finishAbort({
    success: true,
    data: {
      turn_id: active.turn_id,
      status: "aborted",
      aborted: true,
      recovery_branch_id: "receipt-only",
    },
  });
  await flushPromises();
  expect(refreshRoom).toHaveBeenCalledExactlyOnceWith(target, active.turn_id);
  expect(wrapper.get(".turn-card").element).toBe(card);
  expect(wrapper.get(".turn-card").attributes("data-status")).toBe("aborted");
  expect(wrapper.find(".tc-abort-button").exists()).toBe(false);
  expect(wrapper.get(".tc-recovery code").text()).toBe("recovery-branch");
  await wrapper.get(".tc-recovery button").trigger("click");
  await flushPromises();
  const branch = {
    projectId: target.projectId,
    agentId: active.agent_name,
    agentName: "Coder",
    sessionId: active.session_id,
    branchId: "recovery-branch",
  };
  expect(loadRecoveryBranch).toHaveBeenCalledExactlyOnceWith(branch);
  expect(wrapper.emitted("openAgent")).toEqual([[branch]]);
});

it("does not send an abort if the turn has ended while confirmation is open", async () => {
  const active = turn();
  hydrate([entry()], [active]);
  const wrapper = mount(RoomConversation, { props: { ...target, canSend: true } });
  await wrapper.get(".tc-abort-button").trigger("click");
  hydrate([entry()], [{ ...active, status: "closed" }]);
  await wrapper.vm.$nextTick();
  wrapper.getComponent(ConfirmDialog).vm.$emit("confirm");
  await wrapper.vm.$nextTick();
  expect(turnAbort).not.toHaveBeenCalled();
  expect(wrapper.get(".tc-abort-notice").text()).toBe("This turn has already ended.");
});

it("omits the abort action when a card cannot identify its session", () => {
  hydrate([entry()], [turn({ session_id: "" })]);
  const wrapper = mount(RoomConversation, { props: { ...target, canSend: true } });
  expect(wrapper.find(".tc-abort-button").exists()).toBe(false);
});

it.each([
  [{ success: false, error: "agent_offline" }, ".tc-abort-error", "The agent is offline."],
  [
    { success: true, data: { turn_id: "turn-1", status: "closed", already_terminal: true } },
    ".tc-abort-notice",
    "This turn has already ended.",
  ],
  [
    { success: true, data: { turn_id: "turn-1", status: "open", result_pending: true } },
    ".tc-abort-notice",
    "The turn already produced a result and is saving it.",
  ],
])(
  "shows the matching abort outcome and refreshes the current turn",
  async (result, selector, expected) => {
    const active = turn({ status: "waiting_hitl" });
    hydrate([entry()], [active]);
    turnAbort.mockResolvedValue(result);
    const wrapper = mount(RoomConversation, { props: { ...target, canSend: true } });
    await wrapper.get(".tc-abort-button").trigger("click");
    wrapper.getComponent(ConfirmDialog).vm.$emit("confirm");
    await flushPromises();
    expect(wrapper.get(selector).text()).toBe(expected);
    expect(refreshRoom).toHaveBeenCalledExactlyOnceWith(target, active.turn_id);
  },
);

it("groups replies and inserts under the transcript anchor and lazily reads a closed turn once", async () => {
  const closed = turn({ status: "closed", closed_at: "2026-11-26T02:00:06Z" });
  const inserted = entry({
    entry_id: "insert",
    message_id: "insert-message",
    seq: 2,
    content: "Second instruction.",
    human_state: "injected",
    insert_before_turn_id: closed.turn_id,
    injection_step: 1,
    deliveries: [
      delivery({ message_id: "insert-message", injection_step: 1, display_state: "consumed" }),
    ],
  });
  const reply = entry({
    entry_id: "reply",
    message_id: "reply-message",
    seq: 3,
    author_type: "agent",
    author: "agent-1",
    turn_id: closed.turn_id,
    ability: "end_task",
    content: "**Result**\nDetailed reply.",
  });
  const { store, state } = hydrate([entry(), inserted, reply], [closed]);
  const nodes = [ActionNodeSchema.parse({ id: "n1", ability_names: ["read_file"] })];
  loadTurnDetail.mockImplementation(async () => {
    store.setTurnDetail(
      state,
      { projectId: target.projectId, agentId: closed.agent_name, turnId: closed.turn_id },
      { turn: closed, nodes },
    );
  });
  const wrapper = mount(RoomConversation, { props: target });
  expect(
    wrapper.findAll("[data-room-item]").map((item) => item.attributes("data-entry-id")),
  ).toEqual(["entry-1", "insert", undefined]);
  expect(wrapper.get(".entry-human--right").element.firstElementChild?.className).toContain(
    "entry-avatar",
  );
  expect(wrapper.find(".entry-human--right .bubble").exists()).toBe(true);
  expect(wrapper.get(".tc-last").text()).toContain("Result");
  expect(loadTurnDetail).not.toHaveBeenCalled();

  const toggle = wrapper.get(".tc-toggle");
  await toggle.trigger("click");
  await flushPromises();
  expect(wrapper.get(".tc-timeline .node + .insert-note--inline").text()).toContain("step 1");
  expect(wrapper.get(".tc-reply strong").text()).toBe("Result");
  expect(loadTurnDetail).toHaveBeenCalledExactlyOnceWith(target.roomId, closed.turn_id);
  await toggle.trigger("click");
  await toggle.trigger("click");
  expect(loadTurnDetail).toHaveBeenCalledOnce();

  setRoomAlign("left-all");
  await wrapper.vm.$nextTick();
  expect(wrapper.find(".bubble").exists()).toBe(false);
});

it("reloads a cached empty detail when the turn has recorded nodes", async () => {
  const open = turn();
  const { store, state } = hydrate([entry()], [open]);
  const scope = { projectId: target.projectId, agentId: open.agent_name, turnId: open.turn_id };
  store.setTurnDetail(state, scope, { turn: open, nodes: [] });
  const nodes = [ActionNodeSchema.parse({ id: "n1", ability_names: ["read_file"] })];
  loadTurnDetail.mockImplementation(async () => {
    store.setTurnDetail(state, scope, { turn: open, nodes });
  });
  const wrapper = mount(RoomConversation, { props: target });
  expect(wrapper.get(".turn-card").attributes("data-expanded")).toBe("false");

  await wrapper.get(".tc-toggle").trigger("click");
  await flushPromises();
  expect(loadTurnDetail).toHaveBeenCalledExactlyOnceWith(target.roomId, open.turn_id);
  expect(wrapper.find(".tc-empty").exists()).toBe(false);
  expect(wrapper.findAll(".node")).toHaveLength(1);
});

it("shows the optimistic row and a loading skeleton in an empty room", () => {
  useChatStore().addPendingEntry({
    ...target,
    to: target.roomId,
    agentName: "",
    content: "Sending now",
  });
  const wrapper = mount(RoomConversation, { props: target });
  expect(wrapper.get("[data-pending]").text()).toContain("Sending now");
  expect(wrapper.find(".room-skeleton").exists()).toBe(true);
});

it("keeps the activity card in place as the send gains a delivery, a turn, and a reply", async () => {
  const chat = useChatStore();
  const content = "Same text";
  const first = chat.addPendingEntry({ ...target, to: target.roomId, agentName: "", content });
  const second = chat.addPendingEntry({ ...target, to: target.roomId, agentName: "", content });
  const wrapper = mount(RoomConversation, { props: target });
  const cards = () => wrapper.findAll(".turn-card");
  const original = cards().map((card) => card.element);
  expect(original).toHaveLength(2);
  const expectSameCards = () => {
    expect(cards()).toHaveLength(2);
    cards().forEach((card, index) => expect(card.element).toBe(original[index]));
  };

  const accepted = entry({
    content,
    deliveries: [delivery({ turn_id: null, display_state: "queued", delivery_policy: "queue" })],
  });
  chat.attachServerEntryId(target, first.clientSeq, accepted.entry_id);
  chat.onTranscriptEntry(target, accepted);
  hydrate([accepted], []);
  await wrapper.vm.$nextTick();
  expectSameCards();
  expect(chat.pendingOf(target).map(({ clientSeq }) => clientSeq)).toEqual([second.clientSeq]);

  const current = turn({ opened_at: new Date(Date.now() - 100).toISOString() });
  const { store } = hydrate([accepted], [current]);
  store.noteActivity(
    { projectId: target.projectId, agentId: current.agent_name },
    current.turn_id,
    target.roomId,
    { kind: "generating", at: Date.now() },
  );
  await wrapper.vm.$nextTick();
  expectSameCards();
  expect(cards()[0].get(".tc-live").text()).toBe("Generating");
  expect(cards()[1].get(".tc-live").text()).toBe("Waiting to be picked up");

  const reply = entry({
    entry_id: "reply",
    message_id: "reply-message",
    turn_id: current.turn_id,
    seq: 2,
    author_type: "agent",
    author: current.agent_name,
    ability: "end_task",
    content: "Final reply",
  });
  hydrate([accepted, reply], [current]);
  await wrapper.vm.$nextTick();
  expectSameCards();
  expect(cards()[0].get(".tc-last").text()).toBe("Final reply");
  expect(cards()[0].get(".tc-live").text()).toBe("Done");
  expect(cards()[1].get(".tc-live").text()).toBe("Waiting to be picked up");
});

it.each(["response first", "reply first"])(
  "finishes the matching ordinary reply once with %s",
  async (order) => {
    const startedAt = Date.now() - 2000;
    const open = turn({ opened_at: new Date(startedAt).toISOString() });
    const { store } = hydrate([entry()], [open]);
    const reply = entry({
      entry_id: "reply",
      message_id: "reply-message",
      turn_id: open.turn_id,
      seq: 2,
      timestamp: startedAt / 1000 + 1,
      author_type: "agent",
      author: open.agent_name,
      ability: "conversation",
      content: "Ordinary response",
    });
    const noteResponse = (turnId: string) =>
      store.noteActivity(
        { projectId: target.projectId, agentId: open.agent_name },
        turnId,
        target.roomId,
        { kind: "response", at: startedAt + 1100 },
      );
    const wrapper = mount(RoomConversation, { props: target });
    const card = wrapper.get(".turn-card").element;
    if (order === "response first") noteResponse(open.turn_id);
    else hydrate([entry(), reply], [open]);
    noteResponse("other-turn");
    await wrapper.vm.$nextTick();
    expect(wrapper.get(".tc-live").text()).toBe("Picked up · Preparing");

    if (order === "response first") hydrate([entry(), reply], [open]);
    else noteResponse(open.turn_id);
    await wrapper.vm.$nextTick();
    expect(wrapper.get(".turn-card").element).toBe(card);
    expect(wrapper.get(".tc-live").text()).toBe("Done");
    expect(wrapper.get(".tc-last").text()).toBe(reply.content);

    hydrate([entry(), reply], [{ ...open, status: "closed" }]);
    await wrapper.vm.$nextTick();
    expect(wrapper.get(".turn-card").element).toBe(card);
    expect(wrapper.findAll(".tc-last")).toHaveLength(1);
  },
);

it("only renders pending waits for the same project, agent, and turn", () => {
  const waiting = turn({ status: "waiting_hitl" });
  hydrate([entry()], [waiting]);
  const hitl = useHitlStore();
  for (const [promiseId, projectId, turnId] of [
    ["match", target.projectId, waiting.turn_id],
    ["other-turn", target.projectId, "other"],
    ["other-project", "other", waiting.turn_id],
  ]) {
    hitl.onHitlRequest(
      HITLRequestPayloadSchema.parse({
        project_id: projectId,
        agent_id: waiting.agent_name,
        agent_name: "Coder",
        turn_id: turnId,
        promise_id: promiseId,
        ability_name: "review",
        reason: "Please review.",
      }),
    );
  }
  const wrapper = mount(RoomConversation, { props: target });
  expect(wrapper.get(".turn-card").attributes("data-expanded")).toBe("true");
  expect(wrapper.findAll(".tc-wait").map((row) => row.attributes("data-request-id"))).toEqual([
    "match",
  ]);
  expect(wrapper.get(".tc-wait").attributes("data-reply-kind")).toBe("object");
  expect(wrapper.find(".tc-wait input").exists()).toBe(false);
});

it("shows mixed recipient outcomes and keeps a queued fallback out of its own injection timeline", async () => {
  const opened = turn({ opener_delivery_id: "opener" });
  const next = turn({
    turn_id: "turn-next",
    agent_name: "agent-2",
    opener_delivery_id: "queued",
    opener_entry_id: "mixed",
    opener_message_id: "mixed-message",
  });
  const queued = delivery({
    delivery_id: "queued",
    message_id: "mixed-message",
    recipient_id: "agent-2",
    turn_id: null,
    display_state: "queued",
    queue_position: 2,
    queue_reason: "active_turn",
  });
  const mixed = entry({
    seq: 2,
    entry_id: "mixed",
    message_id: "mixed-message",
    content: "A mixed delivery.",
    targets: ["agent-2", "agent-1", "agent-3"],
    deliveries: [
      delivery({ delivery_id: "inserted", message_id: "mixed-message" }),
      queued,
      delivery({
        delivery_id: "failed",
        message_id: "mixed-message",
        recipient_id: "agent-3",
        turn_id: null,
        state: "failed",
        display_state: "failed",
        error: "recipient_unavailable",
      }),
    ],
  });
  const { store, state } = hydrate([entry(), mixed], [opened]);
  const wrapper = mount(RoomConversation, { props: target, attachTo: document.body });
  const row = wrapper.get('[data-entry-id="mixed"]');
  expect(
    row.findAll("[data-delivery-id]").map((item) => item.attributes("data-delivery-id")),
  ).toEqual(["queued", "inserted", "failed"]);
  expect(row.get('[data-delivery-id="queued"]').text()).toContain("Queued · #2");
  expect(row.get('[data-delivery-id="inserted"]').text()).toContain("@Coder");
  expect(row.get('[data-delivery-id="failed"]').text()).toContain("recipient_unavailable");
  await row.get('button[aria-label="Go to the turn for Coder"]').trigger("click");
  expect(document.activeElement).toBe(wrapper.get('[data-turn-id="turn-1"] .tc-toggle').element);

  const updated = {
    ...queued,
    turn_id: next.turn_id,
    state: "processing",
    display_state: "processing",
  };
  store.replaceEntry(state, {
    ...mixed,
    deliveries: [mixed.deliveries[0], updated, mixed.deliveries[2]],
  });
  store.applyPage(
    state,
    {
      project_id: target.projectId,
      room_id: target.roomId,
      entries: [],
      turns: [next],
      next_before_seq: null,
      next_since_seq: 2,
      latest_seq: 2,
      has_more: false,
      read_at: "",
    },
    "incremental",
  );
  await wrapper.vm.$nextTick();
  expect(wrapper.findAll('[data-entry-id="mixed"]')).toHaveLength(1);
  expect(wrapper.find('[data-turn-id="turn-1"] .tc-injected').exists()).toBe(true);
  expect(wrapper.get('[data-turn-id="turn-next"]').find(".tc-injected").exists()).toBe(false);
});

it("keeps cards in historical target order after a recipient leaves the Room", () => {
  const first = turn({ turn_id: "turn-second", agent_name: "agent-1" });
  const second = turn({
    turn_id: "turn-first",
    agent_name: "departed",
    opened_at: "2026-11-26T03:00:00Z",
  });
  hydrate([entry({ targets: ["departed", "agent-1"] })], [first, second]);
  const wrapper = mount(RoomConversation, { props: target });
  expect(wrapper.findAll(".turn-card").map((card) => card.attributes("data-turn-id"))).toEqual([
    "turn-first",
    "turn-second",
  ]);
});

it("targets one delivery for cancellation and verifies retry eligibility before confirming", async () => {
  const queued = delivery({ turn_id: null, display_state: "queued", cancelable: true });
  const failed = delivery({
    delivery_id: "delivery-2",
    recipient_id: "agent-2",
    turn_id: null,
    state: "failed",
    display_state: "failed",
  });
  hydrate([entry({ deliveries: [queued, failed] })], []);
  changeRoomDelivery.mockResolvedValue(undefined);
  checkRoomDeliveryRetry.mockResolvedValueOnce(false).mockResolvedValueOnce(true);
  const wrapper = mount(RoomConversation, {
    props: { ...target, canSend: true },
    global: { stubs: { Teleport: true } },
  });
  await wrapper.get('[data-delivery-id="delivery-1"] button').trigger("click");
  expect(changeRoomDelivery).toHaveBeenCalledExactlyOnceWith(
    target,
    "entry-1",
    "delivery-1",
    "cancel",
  );
  const button = wrapper.get('[data-delivery-id="delivery-2"] button');
  await button.trigger("click");
  await flushPromises();
  expect(wrapper.text()).toContain("This delivery cannot be retried.");
  expect(changeRoomDelivery).toHaveBeenCalledOnce();
  await button.trigger("click");
  await flushPromises();
  expect(checkRoomDeliveryRetry).toHaveBeenLastCalledWith(target, "entry-1", "delivery-2");
  const confirm = wrapper.findAll("button").find((item) => item.text() === "Retry delivery");
  expect(confirm).toBeDefined();
  await confirm!.trigger("click");
  expect(changeRoomDelivery).toHaveBeenLastCalledWith(target, "entry-1", "delivery-2", "retry");
});
