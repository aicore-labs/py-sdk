"""Per-call execution context handed to every handler."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, Mapping, Optional

from .errors import METHOD_NOT_FOUND, RpcError
from .host import HostClient
from . import llm as llm_api

ENV_PREFIX = "AGENT_STUDIO_EXTENSION_"
ENV_KEYS = ("ID", "ROOT", "VERSION", "DATA", "TOKEN")

PROGRESS_METHOD = "$/progress"
SERVICE_READY_METHOD = "service.ready"


class ProcessEnv(Mapping):
    """Read-only view of the ``AGENT_STUDIO_EXTENSION_*`` variables.

    Keys are the short names ``ID``, ``ROOT``, ``VERSION``, ``DATA`` and ``TOKEN``;
    the full variable name is accepted too. A variable the host did not set reads
    as ``""`` instead of raising, so optional values (``DATA``) need no guard.
    """

    def __init__(self, environ: Optional[Mapping] = None) -> None:
        source = os.environ if environ is None else environ
        self._values: Dict[str, str] = {
            key: str(source.get(ENV_PREFIX + key, "") or "") for key in ENV_KEYS
        }

    def __getitem__(self, key: str) -> str:
        name = key[len(ENV_PREFIX):] if key.startswith(ENV_PREFIX) else key
        return self._values[name.upper()]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:
        shown = ", ".join(f"{name}={value!r}" for name, value in self._values.items())
        return f"ProcessEnv({shown})"


@dataclass
class SessionState:
    """State learned from ``initialize``; shared by every :class:`Context`."""

    extension: Dict[str, Any] = field(default_factory=dict)
    host: Dict[str, Any] = field(default_factory=dict)
    capabilities: Dict[str, Any] = field(default_factory=dict)
    initialized: bool = False


class Context:
    """The request a handler is serving.

    ``cancelled`` is set when ``$/cancel`` names this call, so a long handler can
    ``wait()`` on it. The SDK answers ``-32002`` for a cancelled call itself and
    drops anything the handler returns afterwards.
    """

    def __init__(
        self,
        call_id: Any,
        method: str,
        notify: Callable[[Dict[str, Any]], Any],
        state: Optional[SessionState] = None,
        host_client: Optional[HostClient] = None,
    ) -> None:
        self._id = call_id
        self._method = method
        self._notify = notify
        self._state = state if state is not None else SessionState()
        self._host_client = host_client
        self.cancelled = threading.Event()

    @property
    def id(self) -> Any:
        """The JSON-RPC id of this request (``None`` for a notification)."""

        return self._id

    @property
    def method(self) -> str:
        return self._method

    @property
    def extension(self) -> Dict[str, Any]:
        """``initialize.params.extension`` (``id``/``version``), possibly empty."""

        return dict(self._state.extension)

    @property
    def host(self) -> Dict[str, Any]:
        """``initialize.params.host``, possibly empty."""

        return dict(self._state.host)

    @property
    def env(self) -> ProcessEnv:
        return ProcessEnv()

    @property
    def capabilities(self) -> Dict[str, Any]:
        return dict(self._state.capabilities)

    def request(self, method: str, params: Any = None, timeout: Optional[float] = None) -> Any:
        """Send a request to the host (only advertised ``hostRequests`` methods)."""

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

    def wait(self, timeout: Optional[float] = None) -> bool:
        """Block until this call is cancelled; ``True`` when it was."""

        return self.cancelled.wait(timeout)

    def progress(self, percent: float = 0, message: Optional[str] = None, stage: Optional[str] = None) -> bool:
        """Emit ``$/progress`` for this call; ``percent`` is clamped to 0..100."""

        if self._id is None:
            return False
        params: Dict[str, Any] = {"id": str(self._id), "percent": _clamp_percent(percent)}
        if message is not None:
            params["message"] = str(message)
        if stage is not None:
            params["stage"] = str(stage)
        return self.notify(PROGRESS_METHOD, params)

    def report_service(self, port: int, path: Optional[str] = None) -> bool:
        """Announce the loopback service port with ``service.ready``."""

        if isinstance(port, bool) or not isinstance(port, int):
            raise ValueError(f"service port must be an int, got {port!r}")
        if not 1 <= port <= 65535:
            raise ValueError(f"service port must be 1..65535, got {port}")
        params: Dict[str, Any] = {"port": port}
        if path is not None:
            text = str(path)
            if not text.startswith("/"):
                raise ValueError(f"service path must start with '/', got {path!r}")
            params["path"] = text
        return self.notify(SERVICE_READY_METHOD, params)

    def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> bool:
        """Send a notification to the host (bridge events are allow-listed there)."""

        if not isinstance(method, str) or not method:
            raise ValueError(f"notification method must be a non-empty string, got {method!r}")
        envelope: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            envelope["params"] = params
        self._notify(envelope)
        return True


def _clamp_percent(percent: float) -> int:
    try:
        value = int(percent)
    except (TypeError, ValueError):
        raise ValueError(f"progress percent must be a number, got {percent!r}") from None
    return max(0, min(100, value))
