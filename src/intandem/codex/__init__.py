"""The Codex CLI implementer backend, over ``codex app-server``'s stdio JSON-RPC.

No extra dependencies: the client is the shared stdlib transport in
``intandem.backend.jsonrpc``. It needs ``codex`` on PATH, logged in.
"""

from intandem.codex.backend import CodexBackend

__all__ = ["CodexBackend"]
