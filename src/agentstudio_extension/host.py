"""Process -> host JSON-RPC requests.

The as-ext v1 link is full-duplex: the process may call a small host allow-list
(``initialize.params.capabilities.hostRequests``) and the host answers on the
same stream. This module owns the outbound id space, timeouts and cancellation.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .errors import (
    INTERNAL_ERROR,
    METHOD_NOT_FOUND,
    PROCESS_UNAVAILABLE,
    TIMEOUT,
    RpcError,
)

WriteFrame = Callable[[Dict[str, Any]], bool]


@dataclass
class _Pending:
    event: threading.Event = field(default_factory=threading.Event)
    result: Any = None
    error: Optional[RpcError] = None


class HostClient:
    """Outbound JSON-RPC requests over the process stdio link."""

    def __init__(self, write: WriteFrame, default_timeout: float = 120.0) -> None:
        self._write = write
        self._default_timeout = default_timeout
        self._lock = threading.Lock()
        self._pending: Dict[str, _Pending] = {}
        self._next_id = 0
        self._capabilities: List[str] = []

    def set_capabilities(self, methods: Any) -> None:
        if not isinstance(methods, list):
            self._capabilities = []
            return
        self._capabilities = [str(item) for item in methods if isinstance(item, str) and item]

    def capabilities(self) -> List[str]:
        with self._lock:
            return list(self._capabilities)

    def supports(self, method: str) -> bool:
        with self._lock:
            return method in self._capabilities

    def request(self, method: str, params: Any = None, timeout: Optional[float] = None) -> Any:
        if not isinstance(method, str) or not method:
            raise ValueError("host request method must be a non-empty string")
        if not self.supports(method):
            raise RpcError(METHOD_NOT_FOUND, "host request is not supported by the host")
        with self._lock:
            self._next_id += 1
            call_id = f"sdk-{self._next_id}"
            pending = _Pending()
            self._pending[call_id] = pending
        message: Dict[str, Any] = {"jsonrpc": "2.0", "id": call_id, "method": method}
        if params is not None:
            message["params"] = params
        if not self._write(message):
            self._discard(call_id)
            raise RpcError(PROCESS_UNAVAILABLE, "host link is closed")
        if not pending.event.wait(self._default_timeout if timeout is None else timeout):
            self._discard(call_id)
            self._write({"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": call_id}})
            raise RpcError(TIMEOUT)
        if pending.error is not None:
            raise pending.error
        return pending.result

    def handle_response(self, message: Dict[str, Any]) -> bool:
        call_id = message.get("id")
        if not isinstance(call_id, str):
            return False
        with self._lock:
            pending = self._pending.pop(call_id, None)
        if pending is None:
            return False
        error = message.get("error")
        if isinstance(error, dict):
            code = error.get("code")
            pending.error = RpcError(
                code if isinstance(code, int) and not isinstance(code, bool) else INTERNAL_ERROR,
                str(error.get("message") or "") or None,
                error.get("data"),
            )
        else:
            pending.result = message.get("result")
        pending.event.set()
        return True

    def fail_all(self, reason: str = "host link is closed") -> None:
        with self._lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for item in pending:
            item.error = RpcError(PROCESS_UNAVAILABLE, reason)
            item.event.set()

    def _discard(self, call_id: str) -> None:
        with self._lock:
            self._pending.pop(call_id, None)
