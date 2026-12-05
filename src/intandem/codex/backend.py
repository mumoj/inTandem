"""``CodexBackend``: the Codex CLI's ``codex app-server``, over stdio JSON-RPC, as an implementer.

One ``codex app-server`` process per backend (one per task), started on
``health()`` or the first ``create_session()`` in the task directory and
stopped on ``__aexit__``. It runs on whatever ``codex`` is logged in with;
inTandem passes it no credentials.

A session is a Codex thread (``thread/start``); a prompt is a turn
(``turn/start``, which returns at once). ``turn/completed`` ends the turn.
Codex pushes approvals as server requests; each parks a future in a pending
map until the planner answers through ``reply_permission``.

**How protected files are guarded.** Codex has no path rules. The thread runs
in the ``workspace-write`` sandbox, and:

* unattended: ``approvalPolicy: never``. Nothing asks, so a protected edit is
  caught after the fact: a completed ``fileChange`` reports ``FILE_EDITED`` and
  the supervisor's content hash checks the protected files at once.
* attended: ``approvalPolicy: on-request``. A file change approval names only
  its ``itemId``; the paths come from that item's ``item/started``, which the
  translator remembers. Protected or not, every request is parked.

TODO(codex v2): keep protected edits stopping even when unattended:
``on-request`` (or the ``granular`` policy) with unprotected edits accepted
here at once. Verify live how noisy that is for build and test commands.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from intandem import __version__
from intandem.backend.diff import git_diff, git_head
from intandem.backend.errors import BackendError, NotFoundError
from intandem.backend.events import BackendEvent, EventType
from intandem.backend.guard import Guard
from intandem.backend.jsonpath import dig, dig_list, dig_str
from intandem.backend.jsonrpc import MethodNotFound, StdioTransport, Transport, TransportFactory
from intandem.backend.models import (
    FileDiff,
    Health,
    Message,
    ModelRef,
    PermissionReply,
    PermissionRequest,
    QuestionRequest,
    Session,
    SessionStatus,
    TokenUsage,
)
from intandem.claude.guard import matches
from intandem.codex import translate

log = logging.getLogger(__name__)

PROVIDERS = frozenset({"openai", "codex"})
"""Prefixes a model may carry; Codex itself takes bare model IDs."""
INIT_TIMEOUT = 60.0
"""Seconds ``initialize`` may take before the app-server counts as unresponsive."""
SANDBOX = "workspace-write"

_DECISIONS: dict[str, str] = {"once": "accept", "always": "accept", "reject": "decline"}
"""The planner's reply as a Codex approval decision. "always" is ``accept``, not
``acceptForSession``: a session-wide grant could wave a later protected edit
through, so "always" is remembered here instead."""


@dataclass
class _Pending:
    session_id: str
    future: asyncio.Future[tuple[PermissionReply, str | None]]
    protected: list[str] = field(default_factory=list[str])


@dataclass
class _Session:
    id: str
    """The Codex thread id, which is inTandem's session id too."""
    title: str
    guard: Guard
    base: str | None
    """The commit the task directory was at when the session started, for ``diff``."""
    translator: translate.Translator
    model: str | None = None
    turn_id: str | None = None
    """The turn in progress, for ``turn/interrupt``."""
    busy: bool = False
    aborting: bool = False
    closed: bool = False
    always: set[str] = field(default_factory=set[str])
    """Tools the planner allowed for the rest of the session."""
    transcript: list[Message] = field(default_factory=list[Message])
    tokens: TokenUsage = field(default_factory=TokenUsage)


def default_transport(cli: str, cwd: Path) -> Transport:
    return StdioTransport(
        cli,
        cwd,
        args=("app-server",),
        envelope=False,  # The app-server's lines carry no "jsonrpc" field.
        missing=f"the Codex CLI ({cli}) is not on PATH: install it, run `codex login`, "
        "or set --codex-bin",
    )


class CodexBackend:
    """``ImplementerBackend`` over ``codex app-server``. One instance serves one task directory."""

    def __init__(
        self,
        cwd: Path,
        *,
        cli: str = "codex",
        transport_factory: TransportFactory | None = None,
    ) -> None:
        self.cwd = cwd.expanduser().resolve()
        self.cli = cli
        self._factory = transport_factory or default_transport
        self._transport: Transport | None = None
        self._starting = asyncio.Lock()
        self._sessions: dict[str, _Session] = {}
        self._permissions: dict[str, tuple[PermissionRequest, _Pending]] = {}
        self._events: asyncio.Queue[BackendEvent | None] = asyncio.Queue()
        self._ids = itertools.count(1)
        self._version: str | None = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Cancel every pending request, stop the app-server and end the event stream."""
        for _, pending in list(self._permissions.values()):
            if not pending.future.done():
                pending.future.cancel()
        for session in self._sessions.values():
            self._retire(session)
        if self._transport is not None:
            with contextlib.suppress(Exception):
                await self._transport.close()
        self._events.put_nowait(None)

    # ---- the seam ------------------------------------------------------------

    async def health(self) -> Health:
        if self._transport is not None and not self._transport.alive:
            raise BackendError(f"`{self.cli} app-server` is no longer running")
        await self._connected()
        return Health(healthy=True, version=self._version or "unknown")

    async def create_session(self, title: str, guard: Guard) -> Session:
        """A new Codex thread in the task directory. Older threads are retired."""
        transport = await self._connected(restart=True)
        for older in self._sessions.values():
            await self._close_session(older)
        result = await transport.request(
            "thread/start",
            {
                "cwd": str(self.cwd),
                "sandbox": SANDBOX,
                "approvalPolicy": "never" if guard.unattended else "on-request",
                # TODO(codex): developerInstructions naming the protected globs?
            },
        )
        thread_id = dig_str(result, "thread", "id")
        if not thread_id:
            raise BackendError(f"thread/start returned no thread id: {str(result)[:300]}")
        session = _Session(
            id=thread_id,
            title=title,
            guard=guard,
            base=await git_head(self.cwd),
            translator=translate.Translator(thread_id),
            model=dig_str(result, "model"),
        )
        self._sessions[thread_id] = session
        native = {"type": "session_created", "result": result}
        self._emit(
            BackendEvent(
                type=EventType.SESSION_CREATED,
                native_type="codex.thread_started",
                session_id=thread_id,
                model=session.model,
                native=native,
                raw=translate.dumps(native),
            )
        )
        return self._info(session)

    async def get_session(self, session_id: str) -> Session:
        return self._info(self._session(session_id))

    async def guard_subagent(self, session_id: str, guard: Guard, inherited: object = None) -> None:
        """Nothing to do yet.

        TODO(codex): Codex's collab agents run threads of their own
        (``collabAgentToolCall.receiverThreadIds``). Verify whether their
        approvals reach this client, and with which ``threadId``.
        """
        self._session(session_id)

    async def session_status(self) -> dict[str, SessionStatus]:
        return {
            session.id: SessionStatus(type="busy" if session.busy else "idle")
            for session in self._sessions.values()
        }

    async def messages(self, session_id: str, limit: int | None = None) -> list[Message]:
        """This client's own transcript. TODO(codex): ``thread/read`` for restart recovery."""
        transcript = list(self._session(session_id).transcript)
        return transcript[-limit:] if limit else transcript

    async def prompt(
        self, session_id: str, text: str, model: ModelRef | None, agent: str | None = None
    ) -> None:
        """Start a turn. ``turn/start`` returns at once; ``turn/completed`` ends it."""
        session = self._session(session_id)
        if session.closed:
            raise BackendError(f"codex thread {session_id} was closed: start a new one")
        if agent is not None:
            raise BackendError("the codex harness has no agents: leave `agent` unset")
        model_id = _model_id(model)
        transport = await self._connected()
        params: dict[str, Any] = {
            "threadId": session.id,
            "input": [{"type": "text", "text": text}],
        }
        if model_id is not None:
            params["model"] = model_id
        session.aborting = False
        session.transcript.append(translate.user_message(text, f"msg_{next(self._ids)}"))
        self._set_busy(session, True)
        try:
            result = await transport.request("turn/start", params)
        except BackendError as exc:
            self._turn_failed(session, str(exc))
            raise
        session.turn_id = dig_str(result, "turn", "id")
        if model_id is not None:
            session.model = model_id

    async def abort(self, session_id: str) -> bool:
        session = self._session(session_id)
        self._settle_pending(session_id, "aborted")
        if not session.busy:
            return False
        session.aborting = True
        transport = self._transport
        if transport is None or not transport.alive or session.turn_id is None:
            return True
        try:
            await transport.request(
                "turn/interrupt", {"threadId": session.id, "turnId": session.turn_id}
            )
        except BackendError as exc:
            raise BackendError(f"turn/interrupt failed: {exc}") from exc
        return True

    async def permissions(self) -> list[PermissionRequest]:
        return [request for request, _ in self._permissions.values()]

    async def reply_permission(
        self, request_id: str, reply: PermissionReply, message: str | None = None
    ) -> bool:
        entry = self._permissions.get(request_id)
        if entry is None or entry[1].future.done():
            raise NotFoundError(f"no pending permission {request_id}")
        request, pending = entry
        session = self._sessions.get(pending.session_id)
        if reply == "always" and session is not None and not pending.protected:
            session.always.add(request.permission)
        pending.future.set_result((reply, message))
        return True

    async def questions(self) -> list[QuestionRequest]:
        """None yet. TODO(codex): ``item/tool/requestUserInput`` (experimental API)."""
        return []

    async def reply_question(self, request_id: str, answers: list[list[str]]) -> bool:
        return False

    async def reject_question(self, request_id: str) -> bool:
        return False

    async def diff(self, session_id: str) -> list[FileDiff]:
        session = self._session(session_id)
        return await git_diff(self.cwd, session.base)

    async def events(self) -> AsyncIterator[BackendEvent]:
        yield BackendEvent(type=EventType.CONNECTED, native_type="codex.connected", raw="{}")
        while (event := await self._events.get()) is not None:
            yield event
        self._events.put_nowait(None)  # Any later reader ends too.

    # ---- the app-server --------------------------------------------------------

    async def request(self, method: str, params: dict[str, Any]) -> Any:
        """One request to the app-server outside any session, such as ``model/list``."""
        return await (await self._connected()).request(method, params)

    async def _connected(self, *, restart: bool = False) -> Transport:
        """The running app-server, started (or, with ``restart``, restarted) and initialized."""
        async with self._starting:
            transport = self._transport
            if transport is not None and transport.alive:
                return transport
            if transport is not None and not restart:
                raise BackendError(f"`{self.cli} app-server` is no longer running")
            if transport is not None:
                with contextlib.suppress(Exception):
                    await transport.close()
                for session in self._sessions.values():
                    self._retire(session)
            transport = self._factory(self.cli, self.cwd)
            transport.set_notification_handler(self._on_notification)
            transport.set_request_handler(self._on_request)
            await transport.start()
            try:
                result = await asyncio.wait_for(
                    transport.request(
                        "initialize",
                        {
                            "clientInfo": {
                                "name": "intandem",
                                "title": "inTandem",
                                "version": __version__,
                            }
                        },
                    ),
                    timeout=INIT_TIMEOUT,
                )
                await transport.notify("initialized", {})
            except TimeoutError as exc:
                with contextlib.suppress(Exception):
                    await transport.close()
                raise BackendError(f"`{self.cli} app-server` did not answer initialize") from exc
            except BackendError:
                with contextlib.suppress(Exception):
                    await transport.close()
                raise
            # TODO(codex): confirm live which field carries the version.
            self._version = dig_str(result, "userAgent") or "codex"
            self._transport = transport
            return transport

    async def _close_session(self, session: _Session) -> None:
        if session.closed:
            return
        was_busy, turn_id = session.busy, session.turn_id
        self._retire(session)
        transport = self._transport
        if transport is None or not transport.alive or not was_busy or turn_id is None:
            return
        with contextlib.suppress(BackendError):
            await transport.request("turn/interrupt", {"threadId": session.id, "turnId": turn_id})

    def _retire(self, session: _Session) -> None:
        session.closed = True
        session.aborting = False
        self._settle_pending(session.id, "closed")
        self._set_busy(session, False)

    # ---- what the app-server sends ---------------------------------------------

    def _on_notification(self, method: str, params: dict[str, Any]) -> None:
        session = self._sessions.get(dig_str(params, "threadId") or "")
        if session is None:
            native = {"type": "notification", "method": method, "params": params}
            self._emit(
                BackendEvent(
                    type=EventType.OTHER,
                    native_type=f"codex.{method}",
                    native=native,
                    raw=translate.dumps(native),
                )
            )
            return
        if method == "turn/started":
            session.turn_id = dig_str(params, "turn", "id") or session.turn_id
        elif method == "thread/tokenUsage/updated":
            session.tokens = translate.token_usage(dig(params, "tokenUsage", "total"))
        for event in session.translator.notification(method, params):
            self._emit(event)
        if method == "turn/completed":
            self._turn_completed(session, params)

    async def _on_request(self, method: str, params: dict[str, Any]) -> object:
        match method:
            case "item/fileChange/requestApproval":
                return await self._approval(params, "edit")
            case "item/commandExecution/requestApproval":
                return await self._approval(params, "bash")
            case _:
                # TODO(codex): item/tool/requestUserInput -> questions();
                # item/permissions/requestApproval; mcpServer/elicitation/request.
                raise MethodNotFound(method)

    async def _approval(self, params: dict[str, Any], tool: str) -> dict[str, Any]:
        session = self._sessions.get(dig_str(params, "threadId") or "")
        if session is None or session.closed:
            return {"decision": "cancel"}
        item_id = dig_str(params, "itemId") or ""
        paths = session.translator.file_changes.get(item_id, []) if tool == "edit" else []
        hits = [p for p in paths if any(matches(p, g, self.cwd) for g in session.guard.protected)]
        if not hits and (session.guard.unattended or tool in session.always):
            return {"decision": "accept"}
        shell = dig_str(params, "command")
        patterns = hits or paths or ([shell] if shell else [])
        metadata: dict[str, Any] = {"item_id": item_id, "reason": dig_str(params, "reason")}
        if shell:
            metadata["command"] = shell
        if hits:
            metadata["protected"] = hits
        # TODO(codex): metadata["diff"] from the fileChange item's changes, for the preview.
        try:
            reply, _ = await self._ask_permission(session, tool, patterns, metadata)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
            return {"decision": "cancel"}
        return {"decision": _DECISIONS.get(reply, "decline")}

    async def _ask_permission(
        self, session: _Session, tool: str, patterns: list[str], metadata: dict[str, Any]
    ) -> tuple[PermissionReply, str | None]:
        request = PermissionRequest(
            id=f"per_{next(self._ids)}",
            session_id=session.id,
            permission=tool,
            patterns=patterns,
            metadata=metadata,
        )
        pending = _Pending(
            session.id,
            asyncio.get_running_loop().create_future(),
            protected=list(metadata.get("protected", [])),
        )
        self._permissions[request.id] = (request, pending)
        native = {"type": "permission", **request.model_dump(mode="json")}
        self._emit(
            BackendEvent(
                type=EventType.PERMISSION_ASKED,
                native_type="codex.permission",
                session_id=session.id,
                request_id=request.id,
                permission=tool,
                patterns=patterns,
                native=native,
                raw=translate.dumps(native),
            )
        )
        reply: str | None = "cancelled"
        try:
            answered = await pending.future
            reply = answered[0]
            return answered
        finally:
            self._permissions.pop(request.id, None)
            native = {"type": "permission.replied", "request_id": request.id, "reply": reply}
            self._emit(
                BackendEvent(
                    type=EventType.PERMISSION_REPLIED,
                    native_type="codex.permission.replied",
                    session_id=session.id,
                    request_id=request.id,
                    native=native,
                    raw=translate.dumps(native),
                )
            )

    # ---- turns -------------------------------------------------------------------

    def _turn_completed(self, session: _Session, params: dict[str, Any]) -> None:
        turn = dig(params, "turn")
        status = dig_str(turn, "status") or "completed"
        session.transcript.append(
            session.translator.finish(turn, f"msg_{next(self._ids)}", session.model)
        )
        session.turn_id = None
        if status == "interrupted" or session.aborting:
            session.aborting = False
            self._set_busy(session, False)
            self._emit_error(session, "MessageAbortedError", "the turn was interrupted", True)
            return
        if status == "failed":
            self._turn_failed(session, dig_str(turn, "error", "message") or "the turn failed")
            return
        self._set_busy(session, False)
        native = {"type": "turn_completed", "threadId": session.id, "status": status}
        self._emit(
            BackendEvent(
                type=EventType.IDLE,
                native_type="codex.turn_completed",
                session_id=session.id,
                native=native,
                raw=translate.dumps(native),
            )
        )

    def _turn_failed(self, session: _Session, message: str) -> None:
        was_aborting = session.aborting
        session.aborting = False
        self._set_busy(session, False)
        self._emit_error(session, "CodexTurnError", message[:2000], was_aborting)

    def _emit_error(self, session: _Session, name: str, message: str, aborted: bool) -> None:
        native = {"type": "error", "threadId": session.id, "error": message}
        self._emit(
            BackendEvent(
                type=EventType.ERROR,
                native_type="codex.error",
                session_id=session.id,
                error_name=name,
                error_message=message,
                aborted=aborted,
                native=native,
                raw=translate.dumps(native),
            )
        )

    def _set_busy(self, session: _Session, busy: bool) -> None:
        if session.busy == busy:
            return
        session.busy = busy
        native = {"type": "status", "threadId": session.id, "busy": busy}
        self._emit(
            BackendEvent(
                type=EventType.STATUS,
                native_type="codex.status",
                session_id=session.id,
                status="busy" if busy else "idle",
                model=session.model,
                native=native,
                raw=translate.dumps(native),
            )
        )

    def _settle_pending(self, session_id: str, message: str) -> None:
        for _, pending in list(self._permissions.values()):
            if pending.session_id == session_id and not pending.future.done():
                pending.future.cancel(message)

    # ---- helpers ---------------------------------------------------------------

    def _session(self, session_id: str) -> _Session:
        session = self._sessions.get(session_id)
        if session is None:
            raise NotFoundError(f"no such codex thread {session_id}")
        return session

    @staticmethod
    def _info(session: _Session) -> Session:
        return Session.model_validate(
            {
                "id": session.id,
                "title": session.title,
                "cost": 0.0,  # The app-server reports tokens, not cost.
                "tokens": session.tokens,
                "model": session.model,
            }
        )

    def _emit(self, event: BackendEvent) -> None:
        self._events.put_nowait(event)


def _model_id(model: ModelRef | None) -> str | None:
    """The bare Codex model ID for ``model``; ``openai/`` and ``codex/`` are dropped."""
    if model is None:
        return None
    if model.provider_id is None or model.provider_id in PROVIDERS:
        return model.model_id
    raise BackendError(
        f"the codex harness runs Codex's own models, not {model.provider_id!r} ones: "
        "use a bare model ID from list_models, or openai/<model>"
    )


async def list_models(cli: str, cwd: Path) -> list[str]:
    """Model IDs from ``model/list`` on a short-lived ``codex app-server``."""
    backend = CodexBackend(cwd, cli=cli)
    async with backend:
        models: list[str] = []
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {"cursor": cursor} if cursor else {}
            result = await backend.request("model/list", params)
            models.extend(
                model_id for entry in dig_list(result, "data") if (model_id := dig_str(entry, "id"))
            )
            cursor = dig_str(result, "nextCursor")
            if not cursor:
                return models
