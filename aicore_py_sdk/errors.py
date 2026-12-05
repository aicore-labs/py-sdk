"""Canonical as-ext v1 error codes.

Codes, texts and the reserved range are frozen in ``protocol/methods.json``.
Extensions add business codes at ``-32010`` and below, never inside
``-32001 .. -32005``.
"""

from __future__ import annotations

from typing import Any, Dict, FrozenSet

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
TIMEOUT = -32001
CANCELLED = -32002
PROCESS_UNAVAILABLE = -32003
RESOURCE_LIMIT = -32004
UI_NOT_OPEN = -32005
BUSINESS_ERROR_FLOOR = -32010

MESSAGES: Dict[int, str] = {
    PARSE_ERROR: "parse error",
    INVALID_REQUEST: "invalid request",
    METHOD_NOT_FOUND: "method not found or unauthorized",
    INVALID_PARAMS: "invalid params",
    INTERNAL_ERROR: "internal error",
    TIMEOUT: "timeout",
    CANCELLED: "cancelled",
    PROCESS_UNAVAILABLE: "process unavailable",
    RESOURCE_LIMIT: "resource limit",
    UI_NOT_OPEN: "ui not open",
    BUSINESS_ERROR_FLOOR: "business error floor",
}

#: Codes the protocol reserves for transport semantics.
RESERVED_CODES: FrozenSet[int] = frozenset(
    {TIMEOUT, CANCELLED, PROCESS_UNAVAILABLE, RESOURCE_LIMIT, UI_NOT_OPEN}
)


class RpcError(Exception):
    """A JSON-RPC error a handler may raise.

    ``code`` must be negative. Protocol codes get the canonical message from
    :data:`MESSAGES` unless ``message`` overrides it; business codes should pass an
    explicit ``message`` so the caller always sees a stable reason.
    """

    def __init__(self, code: int, message: str | None = None, data: Any = None) -> None:
        if isinstance(code, bool) or not isinstance(code, int) or code >= 0:
            raise ValueError(f"as-ext error code must be a negative int, got {code!r}")
        self.code = code
        self.message = message if message is not None else MESSAGES.get(code, "internal error")
        self.data = data
        super().__init__(self.message)

    def to_error(self) -> Dict[str, Any]:
        error: Dict[str, Any] = {"code": self.code, "message": self.message}
        if self.data is not None:
            error["data"] = self.data
        return error

    def __repr__(self) -> str:
        return f"RpcError({self.code}, {self.message!r})"


def business(code: int, message: str, data: Any = None) -> RpcError:
    """Build an extension-defined business error.

    Business codes live at ``-32010`` and below and must not reuse a protocol code
    from :data:`MESSAGES`.
    """

    if isinstance(code, bool) or not isinstance(code, int) or code > BUSINESS_ERROR_FLOOR or code in MESSAGES:
        raise ValueError(f"business error code {code!r} collides with the protocol; use -32010 or below")
    return RpcError(code, message, data)
