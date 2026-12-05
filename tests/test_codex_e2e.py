"""Smoke test: the Codex backend driving the real ``codex app-server``.

Opt-in, because it runs on the user's own Codex login: set
``INTANDEM_E2E_CODEX=1`` and have a logged-in ``codex`` on PATH. It is skipped
otherwise.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

import pytest

from intandem.backend.events import EventType
from intandem.backend.guard import Guard
from intandem.codex import CodexBackend

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.environ.get("INTANDEM_E2E_CODEX") != "1" or shutil.which("codex") is None,
        reason="needs INTANDEM_E2E_CODEX=1 and a logged-in `codex` on PATH",
    ),
]

PROMPT = (
    "Create a file named hello.txt in the current directory containing the single "
    "line: hi. Do nothing else, and do not ask questions; just stop when it is written."
)


async def test_a_real_turn_writes_a_file_and_reports_tokens(task_dir: Path) -> None:
    edited = False
    async with CodexBackend(task_dir) as backend:
        assert (await backend.health()).healthy
        session = await backend.create_session("e2e", Guard(protected=("instruction.md",)))
        stream = backend.events()
        await backend.prompt(session.id, PROMPT, None)
        async with asyncio.timeout(300):
            async for event in stream:
                if event.type is EventType.FILE_EDITED:
                    edited = True
                elif event.type in (EventType.IDLE, EventType.ERROR):
                    assert event.type is EventType.IDLE, event.error_message
                    break
        info = await backend.get_session(session.id)
    assert (task_dir / "hello.txt").read_text().strip() == "hi"
    assert edited, "no fileChange item completed: did Codex write it from the shell?"
    assert info.tokens is not None
    assert info.tokens.input > 0
