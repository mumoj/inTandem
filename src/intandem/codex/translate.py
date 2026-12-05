"""``codex app-server`` notifications as ``BackendEvent`` and transcript messages.

Every read of a Codex payload by key lives here, as ``antigravity/translate.py``
does for ACP. The ``Translator`` keeps one thread's state between
notifications: the paths each in-flight ``fileChange`` item will write (a file
change approval names only its ``itemId``), and the assistant message the turn
is building, which ``messages()`` serves once ``turn/completed`` arrives.

Wire shapes are from ``codex app-server generate-json-schema`` (codex-cli
0.154.0), not yet recorded live: see ``docs/design/backends.md``.
"""

from __future__ import annotations

import json
from typing import Any

from intandem.backend.events import BackendEvent, EventType, PartUpdate
from intandem.backend.jsonpath import dig, dig_list, dig_str
from intandem.backend.models import CacheUsage, Message, MessageInfo, Part, TokenUsage

PROVIDER = "openai"
_TOOL_DETAIL_LIMIT = 240

TOOL_ITEMS: dict[str, str] = {
    "commandExecution": "bash",
    "fileChange": "edit",
    "mcpToolCall": "mcp",
    "dynamicToolCall": "tool",
    "collabAgentToolCall": "agent",
    "webSearch": "websearch",
}
"""Codex item types that are tool calls, and the tool name inTandem shows for each."""


def dumps(native: object) -> str:
    return json.dumps(native, separators=(",", ":"), default=str)


def file_change_paths(item: object) -> list[str]:
    """The paths a ``fileChange`` item writes, as Codex gave them."""
    return [path for change in dig_list(item, "changes") if (path := dig_str(change, "path"))]


def file_change_diff(item: object) -> str:
    """A ``fileChange`` item's patches, joined, for the dashboard's preview."""
    return "\n".join(
        diff for change in dig_list(item, "changes") if (diff := dig_str(change, "diff"))
    )


def token_usage(breakdown: object) -> TokenUsage:
    """A ``TokenUsageBreakdown`` (``tokenUsage.total`` or ``.last``) in neutral terms."""

    def number(key: str) -> float:
        value = dig(breakdown, key)
        return float(value) if isinstance(value, int | float) else 0.0

    return TokenUsage(
        input=number("inputTokens"),
        output=number("outputTokens"),
        reasoning=number("reasoningOutputTokens"),
        cache=CacheUsage(read=number("cachedInputTokens"), write=number("cacheWriteInputTokens")),
    )


def tool_detail(tool: str, status: str, item: object) -> str:
    """A bounded one-line summary of a tool item, for stall diagnosis."""
    summary = (
        dig_str(item, "command")
        or ", ".join(file_change_paths(item))
        or dig_str(item, "query")
        or dig_str(item, "tool")
    )
    if not summary:
        return f"{tool} ({status})"
    summary = " ".join(summary.split())
    if len(summary) > _TOOL_DETAIL_LIMIT:
        summary = summary[: _TOOL_DETAIL_LIMIT - 1] + "…"
    return f"{tool} ({status}): {summary}"


class Translator:
    """One Codex thread's notifications as neutral events, and its turns as messages."""

    def __init__(self, thread_id: str) -> None:
        self.thread_id = thread_id
        self.file_changes: dict[str, list[str]] = {}
        """In-flight ``fileChange`` item id -> the paths it writes."""
        self._tool_parts: dict[str, Part] = {}
        self._parts: list[Part] = []

    def notification(self, method: str, params: dict[str, Any]) -> list[BackendEvent]:
        """The events one notification makes. The first carries it in ``raw``."""
        events: list[BackendEvent] = []
        match method:
            case "item/started":
                events = self._item(dig(params, "item"), running=True)
            case "item/completed":
                events = self._item(dig(params, "item"), running=False)
            case "item/agentMessage/delta":
                events = self._delta("text", dig_str(params, "delta") or "")
            case "item/reasoning/textDelta" | "item/reasoning/summaryTextDelta":
                events = self._delta("reasoning", dig_str(params, "delta") or "")
            case "error" if dig(params, "willRetry") is True:
                events = [
                    self._event(
                        EventType.STATUS,
                        status="retry",
                        retry_detail=dig_str(params, "error", "message"),
                    )
                ]
            case _:
                # turn/started and turn/completed are the backend's (it owns busy
                # and idle); thread/tokenUsage/updated, turn/diff/updated,
                # item/*/outputDelta, ...: recorded, nothing to act on.
                pass
        if not events:
            events = [self._event(EventType.OTHER)]
        native_type = f"codex.{method}"
        for index, event in enumerate(events):
            event.native_type = native_type
            event.native = params
            event.raw = (
                dumps(params)
                if index == 0
                else dumps({"type": native_type, "derived": event.type.value})
            )
        return events

    def finish(self, turn: object, message_id: str, model: str | None) -> Message:
        """The turn ``turn/completed`` just ended, as one assistant message."""
        parts, self._parts = self._parts, []
        self._tool_parts.clear()
        self.file_changes.clear()
        info = MessageInfo.model_validate(
            {
                "id": message_id,
                "role": "assistant",
                "model_id": model,
                "provider_id": PROVIDER,
                "stop_reason": dig_str(turn, "status"),
            }
        )
        return Message(info=info, parts=parts)

    # ---- notifications ------------------------------------------------------

    def _event(self, kind: EventType, **fields: Any) -> BackendEvent:
        return BackendEvent(type=kind, native_type="", session_id=self.thread_id, **fields)

    def _delta(self, part_type: str, text: str) -> list[BackendEvent]:
        last = self._parts[-1] if self._parts else None
        if last is not None and last.type == part_type:
            last.text = (last.text or "") + text
        else:
            self._parts.append(Part(type=part_type, text=text))
        return [
            self._event(
                EventType.PART_DELTA,
                part=PartUpdate(kind=part_type),
                delta_field="text",
                delta=text,
            )
        ]

    def _item(self, item: object, *, running: bool) -> list[BackendEvent]:
        kind = dig_str(item, "type") or ""
        item_id = dig_str(item, "id") or ""
        if kind == "agentMessage" and not running:
            # The deltas built the text already; the completed item is the truth.
            text = dig_str(item, "text")
            if text is not None:
                self._settle_text(text)
            return []
        tool = TOOL_ITEMS.get(kind)
        if tool is None:
            return []  # reasoning, plan, userMessage, contextCompaction, ...
        status = dig_str(item, "status") or ("inProgress" if running else "completed")
        still = running or status == "inProgress"
        shown = "running" if still else ("error" if status in {"failed", "declined"} else status)
        if kind == "fileChange":
            if still:
                self.file_changes[item_id] = file_change_paths(item)
            else:
                self.file_changes.pop(item_id, None)
        self._record_tool(item_id, tool, shown, item)
        part = PartUpdate(
            kind="tool",
            call_id=item_id,
            tool=tool,
            running=still,
            detail=tool_detail(tool, shown, item),
        )
        events = [self._event(EventType.PART_UPDATED, part=part)]
        if kind == "fileChange" and status == "completed":
            events.append(self._event(EventType.FILE_EDITED, patterns=file_change_paths(item)))
        return events

    def _record_tool(self, item_id: str, tool: str, shown: str, item: object) -> None:
        existing = self._tool_parts.get(item_id)
        output = dig_str(item, "aggregatedOutput")
        if existing is None:
            part = Part(
                type="tool", tool=tool, call_id=item_id, status=shown, input=item, output=output
            )
            self._parts.append(part)
            if item_id:
                self._tool_parts[item_id] = part
            return
        existing.status = shown
        existing.input = item
        if output is not None:
            existing.output = output

    def _settle_text(self, text: str) -> None:
        last = self._parts[-1] if self._parts else None
        if last is not None and last.type == "text":
            last.text = text
        else:
            self._parts.append(Part(type="text", text=text))


def user_message(text: str, message_id: str) -> Message:
    return Message(
        info=MessageInfo(id=message_id, role="user"), parts=[Part(type="text", text=text)]
    )
