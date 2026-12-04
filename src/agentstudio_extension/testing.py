"""In-process harness for the SDK tests and for extension authors.

``run_session`` feeds frames to a real :class:`~agentstudio_extension.Server`
over in-memory pipes and returns everything it emitted, so a handler can be
tested without spawning a process. It is intentionally not a mock: framing,
dispatch, cancellation and shutdown all run for real.

Frames are supplied up front, so the vectors' ``expectSilence`` windows are
validated structurally: a stray frame shifts the emitted sequence and breaks the
next exact match.
"""

from __future__ import annotations

import io
import json
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Union

from .context import Context
from .errors import CANCELLED, INTERNAL_ERROR, INVALID_PARAMS, RpcError
from .framing import DEFAULT_MAX_FRAME_BYTES
from .rpc import Handler
from .server import Server

FrameInput = Union[Dict[str, Any], str, bytes]


@dataclass
class SessionResult:
    """Frames emitted by one session plus how it ended."""

    frames: List[Dict[str, Any]] = field(default_factory=list)
    exit_code: Optional[int] = None
    stderr: str = ""
    timed_out: bool = False

    def __iter__(self) -> Iterator[Dict[str, Any]]:
        return iter(self.frames)

    def __len__(self) -> int:
        return len(self.frames)

    def __getitem__(self, index: int) -> Dict[str, Any]:
        return self.frames[index]


def encode_frames(frames: Sequence[FrameInput]) -> bytes:
    """Render dicts as compact lines; pass ``str``/``bytes`` through verbatim."""

    chunks: List[bytes] = []
    for frame in frames:
        if isinstance(frame, bytes):
            line = frame
        elif isinstance(frame, str):
            line = frame.encode("utf-8")
        else:
            line = json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        chunks.append(line if line.endswith(b"\n") else line + b"\n")
    return b"".join(chunks)


def decode_frames(blob: bytes) -> List[Dict[str, Any]]:
    frames: List[Dict[str, Any]] = []
    for line in blob.decode("utf-8", "replace").split("\n"):
        if not line.strip():
            continue
        try:
            frames.append(json.loads(line))
        except ValueError:
            frames.append({"__unparsed__": line})
    return frames


def run_session(
    handlers: Mapping[str, Handler],
    frames: Sequence[FrameInput],
    max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
    max_concurrent: int = 4,
    on_initialize: Optional[Callable[[Dict[str, Any]], None]] = None,
    on_shutdown: Optional[Callable[[str], None]] = None,
    timeout: float = 10.0,
) -> SessionResult:
    """Run ``frames`` through a server and collect what it emitted."""

    stdout = io.BytesIO()
    stderr = io.StringIO()
    exits: List[int] = []
    server = Server(
        handlers,
        on_initialize=on_initialize,
        on_shutdown=on_shutdown,
        max_frame_bytes=max_frame_bytes,
        max_concurrent=max_concurrent,
        stdin=io.BytesIO(encode_frames(frames)),
        stdout=stdout,
        stderr=stderr,
        exit_fn=exits.append,
    )
    failures: List[BaseException] = []

    def serve_session() -> None:
        try:
            server.run()
        except BaseException as exc:  # noqa: BLE001 - surfaced to the test below
            failures.append(exc)

    worker = threading.Thread(target=serve_session, name="as-ext-session", daemon=True)
    worker.start()
    worker.join(timeout)
    timed_out = worker.is_alive()
    if failures:
        raise failures[0]
    return SessionResult(
        frames=decode_frames(stdout.getvalue()),
        exit_code=exits[-1] if exits else None,
        stderr=stderr.getvalue(),
        timed_out=timed_out,
    )


def echo(ctx: Context, params: Any) -> Any:
    """Canonical ``echo``: params must be an object, returned verbatim."""

    if not isinstance(params, dict):
        raise RpcError(INVALID_PARAMS)
    return params


def fail(ctx: Context, params: Any) -> Any:
    """Canonical ``fail``: always ``-32603``."""

    raise RpcError(INTERNAL_ERROR)


def slow(ctx: Context, params: Any) -> Any:
    """Canonical ``slow``: waits for ``$/cancel`` and reports ``-32002``."""

    ctx.wait()
    raise RpcError(CANCELLED)


def progress(ctx: Context, params: Any) -> Any:
    """Canonical ``progress``: one ``$/progress`` frame, then ``{"ok": true}``."""

    ctx.progress(50, "half way", "work")
    return {"ok": True}


def canonical_handlers() -> Dict[str, Handler]:
    """The four fixed handlers required by the conformance vectors."""

    return {"echo": echo, "fail": fail, "slow": slow, "progress": progress}
