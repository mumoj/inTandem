"""The Codex backend, against an in-memory stand-in for ``codex app-server``.

``FakeCodex`` is a ``Transport`` that answers requests the way codex-cli
0.154.0's schema says it does, and lets each test push the notifications and
approval requests the real app-server would send. ``test_codex_e2e.py``
covers the real CLI.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from intandem.backend.errors import BackendError
from intandem.backend.events import BackendEvent, EventType
from intandem.backend.guard import Guard
from intandem.backend.jsonrpc import NotificationHandler, RequestHandler
from intandem.backend.models import ModelRef
from intandem.codex import CodexBackend
from intandem.codex.translate import token_usage


class FakeCodex:
    """``codex app-server`` without the process."""

    def __init__(self, cli: str, cwd: Path) -> None:
        self.cli = cli
        self.cwd = cwd
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.notified: list[tuple[str, dict[str, Any]]] = []
        self.started = False
        self.closed = False
        self._on_notification: NotificationHandler | None = None
        self._on_request: RequestHandler | None = None
        self._threads = 0
        self._turns = 0

    @property
    def alive(self) -> bool:
        return self.started and not self.closed

    def set_notification_handler(self, handler: NotificationHandler) -> None:
        self._on_notification = handler

    def set_request_handler(self, handler: RequestHandler) -> None:
        self._on_request = handler

    async def start(self) -> None:
        self.started = True

    async def request(self, method: str, params: dict[str, Any]) -> Any:
        if not self.alive:
            raise BackendError("`codex app-server` is not running")
        self.requests.append((method, params))
        match method:
            case "initialize":
                return {"userAgent": "intandem/0.154.0"}
            case "thread/start":
                self._threads += 1
                return {"thread": {"id": f"thr-{self._threads}"}, "model": "gpt-5.6-luna"}
            case "turn/start":
                self._turns += 1
                return {"turn": {"id": f"turn-{self._turns}", "status": "inProgress"}}
            case "turn/interrupt":
                self.send(
                    "turn/completed",
                    threadId=params["threadId"],
                    turn={"id": params["turnId"], "status": "interrupted"},
                )
                return {}
            case _:
                return {}

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        self.notified.append((method, params))

    async def close(self) -> None:
        self.closed = True

    # -- helpers for tests ------------------------------------------------------

    def methods(self) -> list[str]:
        return [method for method, _ in self.requests]

    def send(self, method: str, **params: Any) -> None:
        assert self._on_notification is not None
        self._on_notification(method, params)

    async def ask(self, method: str, **params: Any) -> Any:
        assert self._on_request is not None
        return await self._on_request(method, params)


@pytest.fixture
def fake() -> dict[str, FakeCodex]:
    return {}


@pytest.fixture
def backend(task_dir: Path, fake: dict[str, FakeCodex]) -> CodexBackend:
    def factory(cli: str, cwd: Path) -> FakeCodex:
        fake["agent"] = FakeCodex(cli, cwd)
        return fake["agent"]

    return CodexBackend(task_dir, transport_factory=factory)


async def drain(stream: AsyncIterator[BackendEvent]) -> list[BackendEvent]:
    events: list[BackendEvent] = []
    while True:
        try:
            events.append(await asyncio.wait_for(anext(stream), timeout=0.05))
        except TimeoutError:
            return events


def edit_item(item_id: str, path: str, status: str) -> dict[str, Any]:
    return {
        "type": "fileChange",
        "id": item_id,
        "status": status,
        "changes": [{"path": path, "kind": {"type": "update"}, "diff": "@@ -1 +1 @@\n-a\n+b\n"}],
    }


async def test_handshake_and_thread_start(
    backend: CodexBackend, fake: dict[str, FakeCodex]
) -> None:
    async with backend:
        health = await backend.health()
        session = await backend.create_session("spec", Guard(unattended=True))
    agent = fake["agent"]
    assert health.version == "intandem/0.154.0"
    assert agent.methods() == ["initialize", "thread/start"]
    assert agent.notified[0][0] == "initialized"
    start = agent.requests[1][1]
    assert start["sandbox"] == "workspace-write"
    assert start["approvalPolicy"] == "never"
    assert session.id == "thr-1"


async def test_attended_guard_asks_on_request(
    backend: CodexBackend, fake: dict[str, FakeCodex]
) -> None:
    async with backend:
        await backend.create_session("spec", Guard(unattended=False))
    assert fake["agent"].requests[1][1]["approvalPolicy"] == "on-request"


async def test_a_turn_streams_edits_and_ends_idle(
    backend: CodexBackend, fake: dict[str, FakeCodex]
) -> None:
    async with backend:
        session = await backend.create_session("spec", Guard())
        stream = backend.events()
        await backend.prompt(session.id, "do it", ModelRef.parse("openai/gpt-5.6-luna"))
        agent = fake["agent"]
        assert agent.requests[-1] == (
            "turn/start",
            {
                "threadId": "thr-1",
                "input": [{"type": "text", "text": "do it"}],
                "model": "gpt-5.6-luna",
            },
        )
        agent.send("item/agentMessage/delta", threadId="thr-1", delta="Editing")
        agent.send("item/started", threadId="thr-1", item=edit_item("i1", "a.py", "inProgress"))
        agent.send("item/completed", threadId="thr-1", item=edit_item("i1", "a.py", "completed"))
        agent.send(
            "thread/tokenUsage/updated",
            threadId="thr-1",
            tokenUsage={"total": {"inputTokens": 10, "outputTokens": 4}},
        )
        agent.send("turn/completed", threadId="thr-1", turn={"id": "turn-1", "status": "completed"})
        events = await drain(stream)
        info = await backend.get_session(session.id)
        transcript = await backend.messages(session.id)
    kinds = [event.type for event in events]
    assert EventType.PART_DELTA in kinds
    assert EventType.FILE_EDITED in kinds
    assert kinds[-1] is EventType.IDLE
    edited = next(event for event in events if event.type is EventType.FILE_EDITED)
    assert edited.patterns == ["a.py"]
    assert info.tokens is not None
    assert info.tokens.input == 10
    assert [message.info.role for message in transcript] == ["user", "assistant"]


async def test_abort_interrupts_the_turn(backend: CodexBackend, fake: dict[str, FakeCodex]) -> None:
    async with backend:
        session = await backend.create_session("spec", Guard())
        stream = backend.events()
        await backend.prompt(session.id, "do it", None)
        assert await backend.abort(session.id)
        events = await drain(stream)
    assert ("turn/interrupt", {"threadId": "thr-1", "turnId": "turn-1"}) in fake["agent"].requests
    error = next(event for event in events if event.type is EventType.ERROR)
    assert error.aborted


async def test_unattended_approval_is_accepted_at_once(
    backend: CodexBackend, fake: dict[str, FakeCodex]
) -> None:
    async with backend:
        await backend.create_session("spec", Guard(unattended=True))
        reply = await fake["agent"].ask(
            "item/commandExecution/requestApproval", threadId="thr-1", itemId="c1", command="ls"
        )
    assert reply == {"decision": "accept"}


async def test_protected_edit_is_parked_until_the_planner_answers(
    backend: CodexBackend, fake: dict[str, FakeCodex]
) -> None:
    async with backend:
        await backend.create_session("spec", Guard(protected=("secret.md",), unattended=False))
        agent = fake["agent"]
        agent.send(
            "item/started", threadId="thr-1", item=edit_item("i1", "secret.md", "inProgress")
        )
        asking = asyncio.create_task(
            agent.ask("item/fileChange/requestApproval", threadId="thr-1", itemId="i1")
        )
        await asyncio.sleep(0)
        [request] = await backend.permissions()
        assert request.permission == "edit"
        assert request.patterns == ["secret.md"]
        assert request.metadata["protected"] == ["secret.md"]
        await backend.reply_permission(request.id, "always")
        reply = await asking
    # "always" on a protected edit is still a one-off accept.
    assert reply == {"decision": "accept"}


async def test_agents_and_foreign_models_are_refused(backend: CodexBackend) -> None:
    async with backend:
        session = await backend.create_session("spec", Guard())
        with pytest.raises(BackendError, match="no agents"):
            await backend.prompt(session.id, "x", None, agent="build")
        with pytest.raises(BackendError, match="Codex's own models"):
            await backend.prompt(session.id, "x", ModelRef.parse("anthropic/claude-sonnet-4-6"))


def test_token_usage_maps_codex_fields() -> None:
    usage = token_usage(
        {
            "inputTokens": 100,
            "outputTokens": 20,
            "reasoningOutputTokens": 5,
            "cachedInputTokens": 60,
            "cacheWriteInputTokens": 1,
        }
    )
    assert (usage.input, usage.output, usage.reasoning) == (100, 20, 5)
    assert (usage.cache.read, usage.cache.write) == (60, 1)
