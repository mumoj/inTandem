"""ACP (Agent Client Protocol) client over ``agy acp``'s stdio.

Uses the shared JSON-RPC client in ``intandem.backend.jsonrpc``; this module
configures how ``agy`` is started and preserves the names used by the
Antigravity backend and its tests.
"""

from __future__ import annotations

from pathlib import Path

from intandem.backend.jsonrpc import (
    MethodNotFound,
    NotificationHandler,
    RequestHandler,
    RPCError,
    StdioTransport,
    Transport,
    TransportFactory,
)

ACPError = RPCError
ACPTransport = Transport

__all__ = [
    "ACPError",
    "ACPTransport",
    "MethodNotFound",
    "NotificationHandler",
    "RequestHandler",
    "StdioACPTransport",
    "TransportFactory",
    "default_transport",
]


class StdioACPTransport(StdioTransport):
    """Runs ``[cli, "acp"]`` as a subprocess and communicates over JSON-RPC stdio."""

    def __init__(self, cli: str, cwd: Path) -> None:
        super().__init__(
            cli,
            cwd,
            args=("acp",),
            missing=f"the Antigravity CLI ({cli}) is not on PATH: install Antigravity, "
            "sign in with `agy`, or set --antigravity-bin",
        )


def default_transport(cli: str, cwd: Path) -> ACPTransport:
    return StdioACPTransport(cli, cwd)
