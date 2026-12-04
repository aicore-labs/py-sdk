"""NDJSON framing for the as-ext v1 process link.

The reader reassembles lines at the byte level (a UTF-8 character or a frame may
be split across reads), ignores empty lines, flushes a trailing frame that is
terminated by EOF, and treats a line larger than ``max_frame_bytes`` as a fatal
stream error: it stops reading instead of buffering without bound.
"""

from __future__ import annotations

import io
import json
import threading
from dataclasses import dataclass
from typing import Any, Dict, Iterator, Optional, Tuple, Union

from .errors import MESSAGES, PARSE_ERROR, RESOURCE_LIMIT

#: ``frameBytes`` from methods.json.
DEFAULT_MAX_FRAME_BYTES = 4 * 1024 * 1024
READ_CHUNK_BYTES = 64 * 1024

KIND_REQUEST = "request"
KIND_NOTIFICATION = "notification"
KIND_RESPONSE = "response"
KIND_REJECT = "reject"


class FrameError(Exception):
    """A frame that must not be dispatched."""

    def __init__(self, code: int, raw: bytes = b"", message: Optional[str] = None) -> None:
        self.code = code
        self.message = message if message is not None else MESSAGES.get(code, "invalid request")
        self.raw = raw
        super().__init__(self.message)

    def to_error(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message}


class FatalFrameError(FrameError):
    """The stream is unusable; the reader must stop and the link must close."""


@dataclass(frozen=True)
class Frame:
    """One non-empty line plus its decoded value or decode error."""

    raw: bytes
    value: Any = None
    error: Optional[FrameError] = None


def _as_bytes(chunk: Any) -> bytes:
    if isinstance(chunk, bytes):
        return chunk
    if isinstance(chunk, bytearray):
        return bytes(chunk)
    return str(chunk).encode("utf-8")


def iter_lines(stream: Any, max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES) -> Iterator[bytes]:
    """Yield non-empty lines from a binary or text stream.

    ``read1`` is preferred over ``read``: a buffered ``read`` on a pipe blocks
    until the full chunk size or EOF, which deadlocks an interactive host that
    keeps stdin open and waits for a response to the frame it just wrote.
    """

    read = getattr(stream, "read1", None) or stream.read
    buffer = bytearray()
    while True:
        chunk = read(READ_CHUNK_BYTES)
        if not chunk:
            break
        buffer += _as_bytes(chunk)
        while True:
            index = buffer.find(b"\n")
            if index < 0:
                break
            line = bytes(buffer[:index])
            del buffer[: index + 1]
            if line.endswith(b"\r"):
                line = line[:-1]
            if not line:
                continue
            if len(line) > max_frame_bytes:
                raise FatalFrameError(RESOURCE_LIMIT, line)
            yield line
        if len(buffer) > max_frame_bytes:
            raise FatalFrameError(RESOURCE_LIMIT, bytes(buffer))
    if buffer:
        line = bytes(buffer)
        if line.endswith(b"\r"):
            line = line[:-1]
        if line:
            if len(line) > max_frame_bytes:
                raise FatalFrameError(RESOURCE_LIMIT, line)
            yield line


def _decode(raw: bytes) -> Tuple[Any, Optional[FrameError]]:
    try:
        return json.loads(raw.decode("utf-8")), None
    except (UnicodeDecodeError, ValueError):
        return None, FrameError(PARSE_ERROR, raw)


def iter_frames(stream: Any, max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES) -> Iterator[Frame]:
    """Yield :class:`Frame` objects; a bad line becomes a frame with ``error`` set."""

    for raw in iter_lines(stream, max_frame_bytes):
        value, error = _decode(raw)
        yield Frame(raw=raw, value=value, error=error)


def is_valid_id(value: Any) -> bool:
    """JSON-RPC ids are strings or integers (``True`` is not an id)."""

    return isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool))


def answerable_id(message: Any) -> Any:
    """The id a rejected frame can be answered with, or ``None``."""

    if isinstance(message, dict) and is_valid_id(message.get("id")):
        return message["id"]
    return None


def classify(message: Any) -> str:
    """Classify a decoded frame as request, notification, response or reject."""

    if not isinstance(message, dict):
        return KIND_REJECT
    if message.get("jsonrpc") != "2.0":
        return KIND_REJECT
    if "method" in message:
        method = message.get("method")
        if not isinstance(method, str) or not method:
            return KIND_REJECT
        call_id = message.get("id")
        if call_id is None:
            return KIND_NOTIFICATION
        return KIND_REQUEST if is_valid_id(call_id) else KIND_REJECT
    if "result" in message or "error" in message:
        return KIND_RESPONSE if is_valid_id(message.get("id")) else KIND_REJECT
    return KIND_REJECT


def _is_text_stream(stream: Any) -> bool:
    if isinstance(stream, io.TextIOBase):
        return True
    return getattr(stream, "encoding", None) is not None


class FrameWriter:
    """Write one compact JSON object per line, then flush."""

    def __init__(self, stream: Any, lock: Optional[threading.Lock] = None) -> None:
        self._stream = stream
        self._lock = lock if lock is not None else threading.Lock()
        self._text = _is_text_stream(stream)

    def write(self, message: Dict[str, Any]) -> bool:
        """Serialise and flush one frame; ``False`` when the stream is closed."""

        payload = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        data: Union[str, bytes] = payload + "\n" if self._text else (payload + "\n").encode("utf-8")
        with self._lock:
            try:
                self._stream.write(data)
                self._stream.flush()
            except (ValueError, OSError):
                return False
        return True

    def flush(self) -> None:
        with self._lock:
            try:
                self._stream.flush()
            except (ValueError, OSError):
                pass
