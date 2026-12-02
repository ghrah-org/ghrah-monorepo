"""把登记的快照叠加在窗口处理后的消息上，仅影响当前请求。"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ghrah.chat.message import ChatMessage
from ghrah.context.window import WindowManager

from .envelope import digest
from .spec import (
    AssemblyContext,
    InjectionChannel,
    InjectionEvent,
    InjectionSpec,
    MessagePlacement,
)

logger = logging.getLogger(__name__)


@dataclass
class AssemblyResult:
    messages: list[ChatMessage]
    entries: list[dict[str, Any]]
    overlays: list[dict[str, Any]]
    snapshot_digest: str | None
    snapshot_changed: bool
    budget: dict[str, int] | None = None

    def envelope(self, history: Sequence[ChatMessage], tools: list[dict]) -> dict[str, Any]:
        """记录当前窗口视图与历史的对应位置，保留折叠或临时生成的消息。"""
        positions = {id(message): i for i, message in enumerate(history)}
        view = [
            {"index": positions[id(m)]} if id(m) in positions else {"message": m.to_dict()}
            for m in self.messages
        ]
        envelope = {
            "view": view,
            "snapshot_digest": self.snapshot_digest,
            "snapshot_changed": self.snapshot_changed,
            "assembly_digest": digest([m.to_dict() for m in self.messages]),
            "stable_digest": digest(self.messages[0].to_dict())
            if self.messages and self.messages[0].role == "system"
            else None,
            "persistent": [
                i
                for i, m in enumerate(self.messages)
                if m.role == "user"
                and (m.metadata.get("delivery_id") or (m.source or "").startswith("ability:"))
            ],
            "tool_table_hash": digest(tools),
            "injections": self.entries,
            "overlays": self.overlays,
            "retries": [],
        }
        if self.budget is not None:
            envelope["budget"] = self.budget
        return envelope


SNAPSHOT_HEADER = (
    "Current session context. This snapshot supersedes earlier session-context snapshots."
)


def _render_messages(
    base: Sequence[ChatMessage], entries: list[dict[str, Any]]
) -> tuple[list[ChatMessage], list[dict[str, Any]], str | None]:
    messages = list(base)
    prefix_end = next((i for i, msg in enumerate(messages) if msg.role != "system"), len(messages))
    overlays = []
    texts = {}
    notices = []
    for entry in entries:
        if entry["status"] != "included":
            continue
        if entry["channel"] == InjectionChannel.ONESHOT:
            notices.append(ChatMessage.user(entry["text"], source=f"assembly:{entry['name']}"))
        elif entry["placement"] == MessagePlacement.AFTER_SYSTEM:
            message = ChatMessage.system(entry["text"], source="system:runtime")
            messages.insert(prefix_end, message)
            overlays.append({"index": prefix_end, "message": message.to_dict()})
            prefix_end += 1
        else:
            texts.setdefault(entry["digest"], entry["text"])
    if texts:
        messages.append(
            ChatMessage.user(
                "\n\n".join([SNAPSHOT_HEADER, *texts.values()]), source="assembly:snapshot"
            )
        )
    messages.extend(notices)
    return messages, overlays, digest(list(texts)) if texts else None


class AssemblyRuntime:
    def __init__(self, specs: Sequence[InjectionSpec]) -> None:
        names = [spec.name for spec in specs]
        if len(set(names)) != len(names):
            raise ValueError("Duplicate injection name")
        if any(
            spec.channel in (InjectionChannel.STABLE, InjectionChannel.PERSISTENT) for spec in specs
        ):
            raise ValueError("Stable and persistent messages must come from session history")
        self._snapshot_versions: dict[str, str] = {}
        self._pending: dict[str, set[str]] = {}
        self._specs = sorted(specs, key=lambda spec: (spec.order, spec.name))

    def trigger(self, session_id: str, name: str) -> None:
        """将已登记的一次性通告排入指定会话，相同待发通告合并。"""
        if not any(
            spec.name == name and spec.channel == InjectionChannel.ONESHOT for spec in self._specs
        ):
            raise ValueError(f"Unknown oneshot: {name}")
        self._pending.setdefault(session_id, set()).add(name)

    def on_event(self, session_id: str, event: InjectionEvent) -> None:
        """把当前 Agent 登记了该事件的一次性通知加入会话待发集合。"""
        for spec in self._specs:
            if event in spec.trigger_on:
                self.trigger(session_id, spec.name)

    def discard(self, session_id: str, name: str) -> None:
        """撤回已经不适用的待发通知。"""
        pending = self._pending.get(session_id)
        if pending is not None:
            pending.discard(name)
            if not pending:
                self._pending.pop(session_id)

    def clear_session(self, session_id: str) -> None:
        """清理已结束执行作用域的待发通知和快照记录。"""
        self._pending.pop(session_id, None)
        self._snapshot_versions.pop(session_id, None)

    def acknowledge(self, session_id: str, result: AssemblyResult) -> None:
        """模型调用成功后，移除这次实际发出的通知。"""
        pending = self._pending.get(session_id)
        if pending is None:
            return
        pending.difference_update(
            entry["name"]
            for entry in result.entries
            if entry["channel"] == InjectionChannel.ONESHOT and entry["status"] == "included"
        )
        if not pending:
            self._pending.pop(session_id)

    async def assemble(
        self,
        base_messages: Sequence[ChatMessage],
        ctx: AssemblyContext,
        *,
        retry_from: AssemblyResult | None = None,
        window: WindowManager | None = None,
        budget_ratio: float | None = None,
    ) -> AssemblyResult:
        """读取快照；重试沿用已发送的通知，读取失败时保留其余消息。"""
        entries = []
        pending = self._pending.get(ctx.session_id, set())
        previous_notices = {
            entry["name"]: entry
            for entry in (retry_from.entries if retry_from is not None else ())
            if entry["channel"] == InjectionChannel.ONESHOT
        }
        for spec in self._specs:
            if retry_from is not None and spec.channel == InjectionChannel.ONESHOT:
                previous = previous_notices[spec.name]
                entries.append(previous.copy())
                continue
            entry = {
                "name": spec.name,
                "placement": spec.placement.value,
                "channel": spec.channel.value,
            }
            entries.append(entry)
            if spec.channel == InjectionChannel.ONESHOT and spec.name not in pending:
                entry["status"] = "idle"
                continue
            try:
                payload = await spec.provider(ctx)
            except Exception:
                logger.warning("Context provider %s failed", spec.name, exc_info=True)
                entry["status"] = "failed"
                continue
            if payload is None:
                entry["status"] = "empty"
            else:
                entry.update(status="included", text=payload.text)
                if (
                    spec.channel == InjectionChannel.SNAPSHOT
                    and spec.placement == MessagePlacement.TAIL
                ):
                    entry["digest"] = digest(payload.text)

        messages, overlays, version = _render_messages(base_messages, entries)
        budget = None
        if window is not None:
            base_tokens = window.estimate_tokens(list(base_messages))
            limit = max(0, window.max_tokens - base_tokens)
            if budget_ratio is not None:
                limit = min(limit, int(window.max_tokens * budget_ratio))
            injected = max(0, window.estimate_tokens(messages) - base_tokens)
            for entry in reversed(entries):
                if injected <= limit:
                    break
                if entry["status"] != "included" or (
                    retry_from is not None and entry["channel"] == InjectionChannel.ONESHOT
                ):
                    continue
                entry.update(status="evicted", reason="budget")
                entry.pop("text")
                messages, overlays, version = _render_messages(base_messages, entries)
                injected = max(0, window.estimate_tokens(messages) - base_tokens)
            budget = {
                "window_tokens": window.max_tokens,
                "base_tokens": base_tokens,
                "injection_limit_tokens": limit,
                "injection_tokens": injected,
            }
        changed = self._snapshot_versions.get(ctx.session_id) != version
        if version is None:
            self._snapshot_versions.pop(ctx.session_id, None)
        else:
            self._snapshot_versions[ctx.session_id] = version
        return AssemblyResult(messages, entries, overlays, version, changed, budget)
