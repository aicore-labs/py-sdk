"""The as-ext v1 process server: stdio loop, lifecycle and stdout protection."""

from __future__ import annotations

import os
import sys
import threading
from typing import Any, Callable, Dict, IO, Mapping, Optional, cast, overload

from .context import SERVICE_READY_METHOD, SessionState
from .errors import INVALID_REQUEST, MESSAGES, METHOD_NOT_FOUND, RpcError
from .host import HostClient
from . import llm as llm_api
from .framing import (
    DEFAULT_MAX_FRAME_BYTES,
    KIND_NOTIFICATION,
    KIND_REJECT,
    KIND_RESPONSE,
    FatalFrameError,
    Frame,
    FrameWriter,
    answerable_id,
    classify,
    iter_frames,
)
from .rpc import Dispatcher, Handler
from .typing_support import TypedHandlerT

PROTOCOL_VERSION = 1
DEFAULT_MAX_CONCURRENT = 4
SHUTDOWN_GRACE_SECONDS = 5.0

#: Protocol methods that must never be registered as bridge handlers.
RESERVED_METHODS = frozenset({"initialize", "$/cancel", "$/progress", "$/shutdown", SERVICE_READY_METHOD})


def _default_exit(code: int) -> None:
    """Terminate the process now.

    A handler stuck past the shutdown grace period must not keep the interpreter
    alive, so the default is an immediate exit after flushing the streams.
    """

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # noqa: BLE001 - a closed or broken stream must not block exit
            pass
    os._exit(code)


def _validate_handler_name(name: Any) -> str:
    if not isinstance(name, str) or not name:
        raise ValueError(f"handler name must be a non-empty string, got {name!r}")
    if name in RESERVED_METHODS or name.startswith("$/") or name.startswith("host/"):
        raise ValueError(f"{name!r} is a reserved as-ext method and cannot be a bridge handler")
    return name


class Server:
    """One extension process speaking as-ext v1 over stdio NDJSON.

    ``stdin``/``stdout``/``stderr`` default to the real process streams; inject
    them to run a session in-process (see :func:`agentstudio_extension.testing.run_session`).
    When ``stdout`` is not injected, file descriptor 1 is duplicated as the protocol
    stream and then pointed at stderr, so a stray ``print`` cannot corrupt frames.
    """

    def __init__(
        self,
        handlers: Optional[Mapping[str, Handler]] = None,
        on_initialize: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_shutdown: Optional[Callable[[str], None]] = None,
        max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        stdin: Optional[IO[Any]] = None,
        stdout: Optional[IO[Any]] = None,
        stderr: Optional[IO[Any]] = None,
        exit_fn: Optional[Callable[[int], None]] = None,
    ) -> None:
        self._handlers: Dict[str, Handler] = {}
        for name, handler in dict(handlers or {}).items():
            self.add_handler(name, handler)
        self._on_initialize = on_initialize
        self._on_shutdown = on_shutdown
        self._max_frame_bytes = int(max_frame_bytes)
        self._max_concurrent = int(max_concurrent)
        self._stdin = stdin
        self._stdout = stdout
        self._stderr = stderr
        self._exit_fn = exit_fn if exit_fn is not None else _default_exit
        self._state = SessionState()
        self._write_lock = threading.Lock()
        self._writer: Optional[FrameWriter] = None
        self._host_client: Optional[HostClient] = None
        self._dispatcher: Optional[Dispatcher] = None
        self._shutdown_notified = False
        self._stop_reason = "eof"

    def add_handler(self, name: str, handler: Handler) -> None:
        if not callable(handler):
            raise TypeError(f"handler for {name!r} is not callable")
        self._handlers[_validate_handler_name(name)] = handler

    def run(self) -> int:
        """Serve until ``$/shutdown``, EOF or a fatal frame; return the exit code."""

        stdin, stdout = self._open_streams()
        writer = FrameWriter(stdout, self._write_lock)
        self._writer = writer
        self._host_client = HostClient(writer.write)
        self._dispatcher = Dispatcher(
            writer.write,
            self._handlers,
            state=self._state,
            max_concurrent=self._max_concurrent,
            log=self.log,
            host_client=self._host_client,
        )
        exit_code = 0
        try:
            for frame in iter_frames(stdin, self._max_frame_bytes):
                requested = self._dispatch_frame(frame)
                if requested is not None:
                    exit_code = requested
                    break
        except FatalFrameError as exc:
            self.log(f"as-ext: fatal stream error {exc.code} ({exc.message}); closing the link")
            self._stop_reason = "fatal stream error"
            exit_code = 1
        except KeyboardInterrupt:
            self._stop_reason = "interrupted"
            exit_code = 0
        finally:
            self._notify_shutdown(self._stop_reason)
            self._stop_workers()
        self._exit(exit_code)
        return exit_code

    def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> bool:
        """Emit a notification from the process itself (bridge events).

        Returns False when the server has not started writing yet; raises on an
        empty method so a typo fails fast during startup.
        """

        if not isinstance(method, str) or not method.strip():
            raise ValueError("notify requires a non-empty method")
        writer = self._writer
        if writer is None:
            return False
        message: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        writer.write(message)
        return True

    def request(self, method: str, params: Any = None, timeout: Optional[float] = None) -> Any:
        """Send a host request (only methods advertised by ``initialize``)."""

        if self._host_client is None:
            raise RpcError(METHOD_NOT_FOUND, "host request is not supported by the host")
        return self._host_client.request(method, params, timeout)

    def llm_models(self, timeout: Optional[float] = None) -> llm_api.LLMModels:
        """Return the models the host granted to this extension."""

        if self._host_client is None:
            raise RpcError(METHOD_NOT_FOUND, "host request is not supported by the host")
        return llm_api.models(self._host_client, timeout)

    def llm_chat(
        self,
        request: llm_api.LLMChatRequest,
        timeout: Optional[float] = None,
    ) -> llm_api.LLMChatResult:
        """Run one non-streaming chat through the host."""

        if self._host_client is None:
            raise RpcError(METHOD_NOT_FOUND, "host request is not supported by the host")
        return llm_api.chat(self._host_client, request, timeout)

    def report_service(self, port: int, path: Optional[str] = None) -> bool:
        """Announce a loopback service with ``service.ready``."""

        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError(f"report_service: port must be an int in 1-65535, got {port!r}")
        if path is not None and (not isinstance(path, str) or not path.startswith("/")):
            raise ValueError("report_service: path must be an absolute path starting with /")
        params: Dict[str, Any] = {"port": port}
        if path is not None:
            params["path"] = path
        return self.notify(SERVICE_READY_METHOD, params)

    def log(self, message: str) -> None:
        """Write one line to stderr; never to the protocol stream."""

        # The injected stream may be binary even though sys.stderr is text.
        stream: Any = self._stderr if self._stderr is not None else sys.stderr
        try:
            stream.write(message + "\n")
            stream.flush()
        except TypeError:
            stream.write((message + "\n").encode("utf-8"))
        except (ValueError, OSError):
            pass

    def _open_streams(self) -> "tuple[IO[Any], IO[Any]]":
        stdin: IO[Any]
        if self._stdin is not None:
            stdin = self._stdin
        else:
            stream = sys.stdin
            if stream is None:
                raise RuntimeError("as-ext: no stdin available; run the server inside an extension process")
            stdin = getattr(stream, "buffer", stream)
        if self._stdout is not None:
            return stdin, self._stdout
        return stdin, self._claim_stdout()

    def _claim_stdout(self) -> IO[Any]:
        sys.stdout.flush()
        sys.stderr.flush()
        protocol_fd = os.dup(1)
        os.dup2(2, 1)
        # sys.stdout still wraps fd 1, which is stderr now: print() is safe.
        self._stdout = open(protocol_fd, "wb", buffering=0)
        return self._stdout

    def _dispatch_frame(self, frame: Frame) -> Optional[int]:
        if frame.error is not None:
            self._write_error(None, frame.error.code, frame.error.message)
            return None
        message = frame.value
        kind = classify(message)
        if kind == KIND_REJECT:
            self._write_error(answerable_id(message), INVALID_REQUEST, MESSAGES[INVALID_REQUEST])
            return None
        if kind == KIND_RESPONSE:
            if self._host_client is not None:
                self._host_client.handle_response(message)
            return None
        if kind == KIND_NOTIFICATION:
            return self._handle_notification(message)
        # run() builds the dispatcher before the first frame is read.
        cast(Dispatcher, self._dispatcher).dispatch_request(message)
        return None

    def _handle_notification(self, message: Dict[str, Any]) -> Optional[int]:
        method = message.get("method")
        params = message.get("params")
        if method == "initialize":
            return self._handle_initialize(params)
        if method == "$/shutdown":
            self._stop_reason = "$/shutdown"
            return 0
        if method == "$/cancel":
            if isinstance(params, dict):
                cast(Dispatcher, self._dispatcher).cancel(params.get("id"))
            return None
        self.log(f"as-ext: ignoring notification {method!r}")
        return None

    def _handle_initialize(self, params: Any) -> Optional[int]:
        if not isinstance(params, dict):
            self.log("as-ext: initialize carried no params object; exiting")
            self._stop_reason = "invalid initialize"
            return 1
        protocol = params.get("protocol")
        if isinstance(protocol, bool) or not isinstance(protocol, int) or protocol != PROTOCOL_VERSION:
            self.log(f"as-ext: unsupported protocol {protocol!r}; this process speaks {PROTOCOL_VERSION}")
            self._stop_reason = "protocol mismatch"
            return 1
        first = not self._state.initialized
        self._state.extension = dict(params.get("extension") or {})
        self._state.host = dict(params.get("host") or {})
        self._state.capabilities = dict(params.get("capabilities") or {})
        if self._host_client is not None:
            self._host_client.set_capabilities(self._state.capabilities.get("hostRequests"))
        self._state.initialized = True
        if first and self._on_initialize is not None:
            self._on_initialize(params)
        return None

    def _notify_shutdown(self, reason: str) -> None:
        if self._shutdown_notified:
            return
        self._shutdown_notified = True
        if self._on_shutdown is None:
            return
        try:
            self._on_shutdown(reason)
        except Exception:  # noqa: BLE001 - a shutdown hook must not block the exit
            self.log("as-ext: on_shutdown hook raised")

    def _stop_workers(self) -> None:
        if self._host_client is not None:
            self._host_client.fail_all()
        dispatcher = self._dispatcher
        if dispatcher is None:
            return
        if not dispatcher.drain(SHUTDOWN_GRACE_SECONDS):
            self.log("as-ext: pending calls outlived the shutdown grace period; cancelling them")
        dispatcher.shutdown(0.0)

    def _write_error(self, call_id: Any, code: int, message: str) -> None:
        writer = self._writer
        if writer is None:
            return
        writer.write({"jsonrpc": "2.0", "id": call_id, "error": {"code": code, "message": message}})

    def _exit(self, code: int) -> None:
        writer = self._writer
        if writer is not None:
            writer.flush()
        self._exit_fn(code)


class Serve(Server):
    """The module-level singleton, with decorator based registration."""

    # The first overload keeps the decorated function's own signature: a handler
    # annotated ``(Context, EchoParams) -> EchoResult`` stays exactly that, so the
    # generated TypedDicts survive decoration. ``add_handler`` is not overloaded
    # because it returns ``None`` at runtime; an overload there could only promise
    # a return type the implementation does not produce.
    @overload
    def handler(self, name: str) -> Callable[[TypedHandlerT], TypedHandlerT]:
        ...

    # mypy only compares the ``(self, name)`` parameters when deciding that a
    # variant is unreachable, so it cannot see that a callable which is not
    # ``(Context, P) -> R`` shaped still needs this fallback.
    @overload
    def handler(self, name: str) -> Callable[[Handler], Handler]:  # type: ignore[overload-cannot-match]
        ...

    def handler(self, name: str) -> Callable[[Handler], Handler]:
        """``@serve.handler("quotes.get")`` registers ``quotes.get``."""

        def register(handler: Handler) -> Handler:
            self.add_handler(name, handler)
            return handler

        return register


serve = Serve()


def run() -> int:
    """Run the module-level :data:`serve` server."""

    return serve.run()
