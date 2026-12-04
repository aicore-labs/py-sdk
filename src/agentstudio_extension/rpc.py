"""Request dispatch: pending map, bounded worker pool, ``$/cancel``.

The dispatcher answers inbound requests. Outbound host requests are owned by
:mod:`agentstudio_extension.host` and are limited to the methods advertised by
the host. ``params`` are passed to the handler untouched, so shape validation
(for example "``echo`` needs an object") belongs to the handler, not to the SDK.
"""

from __future__ import annotations

import queue
import threading
import time
import traceback
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from .context import Context, SessionState
from .errors import CANCELLED, INTERNAL_ERROR, METHOD_NOT_FOUND, RESOURCE_LIMIT, RpcError
from .host import HostClient

Handler = Callable[[Context, Any], Any]
_UNSET = object()


@dataclass
class _Pending:
    key: "tuple[str, str]"
    call_id: Any
    method: str
    ctx: Context
    done: bool = False


class WorkerPool:
    """Fixed-size daemon thread pool.

    Daemon threads matter: after ``$/shutdown`` a handler stuck past the grace
    period must not keep the interpreter alive.
    """

    def __init__(self, size: int, name: str = "as-ext-handler") -> None:
        self._queue: "queue.Queue[Optional[Callable[[], None]]]" = queue.Queue()
        self._threads: List[threading.Thread] = []
        self._closed = False
        for index in range(max(1, size)):
            thread = threading.Thread(target=self._loop, name=f"{name}-{index}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def submit(self, task: Callable[[], None]) -> None:
        if not self._closed:
            self._queue.put(task)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for _ in self._threads:
            self._queue.put(None)

    def _loop(self) -> None:
        while True:
            task = self._queue.get()
            if task is None:
                return
            try:
                task()
            except BaseException:  # a broken task must not kill the worker
                traceback.print_exc()


class Dispatcher:
    """Dispatch inbound requests and notifications for one process generation."""

    def __init__(
        self,
        write: Callable[[Dict[str, Any]], Any],
        handlers: Dict[str, Handler],
        state: Optional[SessionState] = None,
        max_concurrent: int = 4,
        log: Optional[Callable[[str], None]] = None,
        host_client: Optional[HostClient] = None,
    ) -> None:
        self._write = write
        self._handlers = dict(handlers)
        self._state = state if state is not None else SessionState()
        self._max = max(1, int(max_concurrent))
        self._host_client = host_client
        self._log = log if log is not None else (lambda message: None)
        self._lock = threading.Lock()
        self._pending: Dict["tuple[str, str]", _Pending] = {}
        self._pool = WorkerPool(self._max)

    def dispatch_request(self, message: Dict[str, Any]) -> bool:
        """Start a request; ``False`` when it was answered with an error."""

        call_id = message.get("id")
        # ``Any`` keeps the runtime narrowing below while mypy sees a str|None union.
        method: Any = message.get("method")
        handler = self._handlers.get(method) if isinstance(method, str) else None
        if handler is None:
            self._respond_error(call_id, RpcError(METHOD_NOT_FOUND))
            return False
        pending = _Pending(key=_key(call_id), call_id=call_id, method=method, ctx=self._new_context(call_id, method))
        with self._lock:
            saturated = len(self._pending) >= self._max
            if not saturated:
                self._pending[pending.key] = pending
        if saturated:
            self._respond_error(call_id, RpcError(RESOURCE_LIMIT))
            return False
        params = message.get("params")
        self._pool.submit(lambda: self._execute(pending, handler, params))
        return True

    def cancel(self, raw_id: Any) -> bool:
        """Cancel a call: set its event, answer ``-32002``, drop later results."""

        if raw_id is None:
            return False
        with self._lock:
            pending = self._find(raw_id)
            if pending is None or pending.done:
                return False
            pending.done = True
            self._pending.pop(pending.key, None)
        pending.ctx.cancelled.set()
        self._write_direct(
            {"jsonrpc": "2.0", "id": pending.call_id, "error": RpcError(CANCELLED).to_error()}
        )
        return True

    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def drain(self, timeout: float = 0.0) -> bool:
        """Wait until no call is in flight; ``True`` when the map emptied."""

        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if self.pending_count() == 0:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)

    def cancel_all(self) -> int:
        with self._lock:
            call_ids = [pending.call_id for pending in self._pending.values()]
        cancelled = 0
        for call_id in call_ids:
            if self.cancel(call_id):
                cancelled += 1
        return cancelled

    def shutdown(self, timeout: float = 0.0) -> None:
        self.drain(timeout)
        self.cancel_all()
        self._pool.close()

    def _new_context(self, call_id: Any, method: str) -> Context:
        return Context(call_id, method, self._write, self._state, self._host_client)

    def _find(self, raw_id: Any) -> Optional[_Pending]:
        pending = self._pending.get(_key(raw_id))
        if pending is not None:
            return pending
        text = str(raw_id)
        for candidate in self._pending.values():
            if str(candidate.call_id) == text:
                return candidate
        return None

    def _execute(self, pending: _Pending, handler: Handler, params: Any) -> None:
        try:
            result = handler(pending.ctx, params)
        except RpcError as exc:
            self._finish(pending, error=exc)
        except Exception:  # noqa: BLE001 - handler failures become -32603
            self._log(f"as-ext: handler {pending.method!r} failed\n{traceback.format_exc()}")
            self._finish(pending, error=RpcError(INTERNAL_ERROR))
        else:
            self._finish(pending, result=result)

    def _finish(self, pending: _Pending, result: Any = _UNSET, error: Optional[RpcError] = None) -> bool:
        with self._lock:
            if pending.done:
                return False
            pending.done = True
            self._pending.pop(pending.key, None)
        if error is not None:
            envelope = {"jsonrpc": "2.0", "id": pending.call_id, "error": error.to_error()}
        else:
            envelope = {"jsonrpc": "2.0", "id": pending.call_id, "result": None if result is _UNSET else result}
        self._write_envelope(envelope, pending.call_id)
        return True

    def _write_envelope(self, envelope: Dict[str, Any], call_id: Any) -> None:
        try:
            self._write(envelope)
        except (TypeError, ValueError):
            self._log(f"as-ext: result for {call_id!r} is not JSON serialisable")
            self._write_direct(
                {"jsonrpc": "2.0", "id": call_id, "error": RpcError(INTERNAL_ERROR).to_error()}
            )

    def _respond_error(self, call_id: Any, error: RpcError) -> None:
        if call_id is None:
            return
        self._write_direct({"jsonrpc": "2.0", "id": call_id, "error": error.to_error()})

    def _write_direct(self, envelope: Dict[str, Any]) -> None:
        try:
            self._write(envelope)
        except (TypeError, ValueError):
            self._log(f"as-ext: dropped an unserialisable frame for {envelope.get('id')!r}")


def _key(call_id: Any) -> "tuple[str, str]":
    return (type(call_id).__name__, str(call_id))
